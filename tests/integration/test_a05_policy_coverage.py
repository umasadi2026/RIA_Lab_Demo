"""R22. Compare against the original PDF independently of production selection."""
import json
import subprocess
import unittest
from dataclasses import replace
from unittest.mock import patch
from uuid import UUID

from backend import investigations as states
from backend.agents import a05, a05_runtime as runtime
from backend.tools import documents, evidence_package as t05
from tests.integration import test_a05_runtime as capture, test_case_evidence as fixtures
from tests.unit import test_a05 as specialist


class PolicyCoverage(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.page = subprocess.check_output([
            documents._reader(), "-f", "1", "-l", "1", "-enc", "UTF-8", "-eol", "unix",
            "-nopgbrk", "data/documents/DOC-005.pdf", "-"
        ]).decode("utf-8")
        lines = cls.page.splitlines(keepends=True)
        cls.bad = {f"missing {line.split()[0]}": cls.page.replace(line, "")
                   for line in lines[3:9]}
        cls.bad.update({
            "old route": lines[6].rstrip(),
            "changed wording": cls.page.replace("inclusive", "exclusive"),
            "changed safety": cls.page.replace("must approve", "may approve"),
            "changed version": cls.page.replace("version 1.0", "version 1.1"),
            "duplicate": cls.page + lines[8],
            "substitute": cls.page.replace(lines[5], lines[8]),
            "reorder": cls.page.replace(lines[4] + lines[5], lines[5] + lines[4]),
            "CRLF": cls.page.replace("\n", "\r\n"),
            "truncated": cls.page[:-1],
            "oversize": cls.page * 2,
        })

    def test_assembly_refuses_damage(self):
        f = fixtures.CaseReads()
        self.addCleanup(f.doCleanups)
        f.setUp()
        f.seed()
        original = documents.extract_pdf_text("DOC-005")
        page, = original.pages
        self.assertEqual(page.text, self.page)
        mutations = {name: (replace(page, text=text),) for name, text in self.bad.items()}
        mutations.update(number=(replace(page, page_number=2),),
                         document=(replace(page, document_id="DOC-004"),),
                         path=(replace(page, file_path="unstructured/DOC-004.pdf"),),
                         repeated=(page, page))
        for name, pages in mutations.items():
            # Leave T03's separate applicability read intact. Damage only T05's selection input.
            with self.subTest(name=name), patch.object(
                    t05, "extract_pdf_text", return_value=replace(original, pages=pages)) as read:
                result = t05.assemble_evidence_package(f.request, parent=f.parent)
                read.assert_called_once_with("DOC-005")
                self.assertEqual(result.status, "rejected")
                self.assertIn(result.reason, ("policy_text", "policy_locator", "policy_sections",
                                              "invalid_binding"))
                self.assertIsNone(result.package)
                self.assertTrue(result.events)

    def test_proposal_refuses_damage(self):
        f = fixtures.CaseReads()
        self.addCleanup(f.doCleanups)
        f.setUp()
        f.seed()
        p = t05.assemble_evidence_package(f.request, parent=f.parent).package
        self.assertIsNotNone(a05._proposal(p))
        mutations = {name: dict(excerpt=text) for name, text in self.bad.items()}
        mutations.update(number=dict(page_number=2), document=dict(source_id="DOC-004"),
                         version=dict(source_version="1.1"), origin=dict(origin="model_extracted"),
                         absent=dict(excerpt=None))
        for name, fields in mutations.items():
            with self.subTest(name=name):
                ref = p.policy.original.model_copy(update=fields)
                policy = p.policy.model_copy(update={"original": ref})
                with self.assertRaises(ValueError):
                    a05._proposal(p.model_copy(update={"policy": policy}))

    def test_public_refusal_of_route_only(self):
        def shorten(result):
            p = result.package
            ref = p.policy.original.model_copy(update={"excerpt": self.bad["old route"]})
            policy = p.policy.model_copy(update={"original": ref})
            return result.model_copy(update={"package": p.model_copy(update={"policy": policy})})

        for n in (1, 3, 4):
            with self.subTest(n=n):
                case = specialist.Assessment()
                self.addCleanup(case.doCleanups)
                case.seed(n)
                case.stopped(case.alter(shorten), "technical_failure")

    def test_complete_persisted_page(self):
        case = capture.Runtime()
        self.addCleanup(case.doCleanups)
        case.setUp()
        for n in (1, 3, 4):
            with self.subTest(n=n):
                case.seed(n)
                body = case.capture("supported")
                ref = body["package"]["policy"]["original"]
                self.assertEqual(ref["excerpt"], self.page)
                result = body["result"]
                self.assertEqual(result["policy_reference"], ref)
                state = states.get_history(case.key)[-1]
                for refs in (state.model_dump(mode="json")["evidence"], result["evidence"]):
                    self.assertEqual([r for r in refs if r["source_id"] == "DOC-005"], [ref])
                for purpose in ("historical", "current_review"):
                    view = runtime.get_assessment(UUID(result["result_id"]), purpose=purpose)
                    self.assertEqual(json.loads(view.record.model_dump_json()), body)
                for receipt in states._RUNTIME.glob("t05-*.json"):
                    self.assertNotIn("Northstar Example Health Plan", receipt.read_text())
