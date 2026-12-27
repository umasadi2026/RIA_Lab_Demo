"""Synthetic WP07B checks. The explicit module entry point alone runs the real demo."""
import unittest
from dataclasses import replace
from datetime import date
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

from backend.agents import a04_grounding as g
from backend.contracts.a04 import A04Task, DocumentDecision, DocumentInterpretation, Passage
from backend.contracts.common import EvidenceReference
from backend.tools import sources
from backend.tools.documents import Extraction, Page

A, B = "DOC-001", "DOC-002"
LINE = "Approved AUTH-123\n  2026-02-03"


def task(*ids):
    return A04Task(investigation_id=uuid4(), investigation_version=1, claim_id="CLM-811",
                   objective="Check literal citations only",
                   documents=tuple(EvidenceReference(kind="row", table="document_index",
                                   source_id=k, source_version="1.0") for k in ids))


def page(key=A, number=1, text=LINE):
    return Page(key, f"unstructured/{key}.pdf", number, text)


def decision(text=LINE, key=A, number=1, label="first", intent="ambiguous", **fields):
    ref = EvidenceReference(kind="page", source_id=key, source_version="1.0", page_number=number,
                            origin="model_extracted", excerpt=text)
    return DocumentDecision(decision_id=label, intent=intent, **fields,
                            passages=(Passage(fields=("intent", *fields), page=ref),))


def candidate(*items, key=A, **kwargs):
    return DocumentInterpretation(document_id=key, source_version="1.0", outcome="findings",
                                  decisions=items, **kwargs)


class GroundingTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(patch.object(sources, "_ROOT", root))
        folder = root / "data/documents"
        folder.mkdir(parents=True)
        self.files = folder
        for key in (A, B):
            (folder / f"{key}.pdf").write_bytes(b"fixture")
        self.enterContext(patch.dict(g._SHA256, dict.fromkeys((A, B), sha256(b"fixture").hexdigest().upper())))
        self.outputs = {A: Extraction("ok", (page(), page(A, 2, "Cancelled AUTH-123"))),
                        B: Extraction("ok", (page(B, 1, "Other"),))}
        self.read = self.enterContext(patch.object(g, "extract_pdf_text", side_effect=self.outputs.__getitem__))

    def check(self, *args, **kwargs):
        result = g.verify_grounding(g.prepare_documents(task(A)), (candidate(decision(*args, **kwargs)),))
        return result.checks[0]

    def test_multiple_documents(self):
        prepared = g.prepare_documents(task(B, A))
        self.assertEqual([d.pages for d in prepared.context()], [self.outputs[k].pages for k in (B, A)])
        self.assertEqual(prepared.documents[1].digest, g._SHA256[A])
        self.assertEqual(self.read.call_count, 2)

    def test_scope(self):
        for ids in [(A, "DOC-999"), (A, A)]:
            with self.assertRaises(ValueError):
                g.prepare_documents(task(*ids))
        self.read.assert_not_called()

    def test_integrity(self):
        (self.files / f"{A}.pdf").write_bytes(b"changed")
        self.assertEqual(g.prepare_documents(task(A)).documents[0].error, "integrity_mismatch")
        self.read.assert_not_called()

    def test_partial(self):
        for pages in [(page(), page(A, 3)), (page(), page(A, 2, " "))]:
            self.outputs[A] = Extraction("ok", pages)
            p = g.prepare_documents(task(A))
            self.assertEqual(p.documents[0].status, "partial")
            self.assertEqual(p.documents[0].pages, pages)
            with self.assertRaises(ValueError):
                p.context()

    def test_errors(self):
        for error, status in [("unreadable_pdf", "unreadable"), ("reader_timeout", "technical_error")]:
            self.outputs[A] = Extraction("technical_failure", error=error)
            self.assertEqual(g.prepare_documents(task(A)).documents[0].status, status)
            self.assertEqual(self.check().error, "unavailable_document")

    def test_invalid_identity(self):
        for bad in (page(B), page(), page(A, 0), replace(page(A, 2), file_path="wrong")):
            self.outputs[A] = Extraction("ok", (page(), bad))
            self.assertEqual(g.prepare_documents(task(A)).documents[0].error, "invalid_page")

    def test_budget(self):
        p = g.prepare_documents(task(A), max_chars=len(LINE))
        self.assertIn("context_limit_exceeded", p.limitations)
        self.assertEqual(len(p.documents[0].pages), 2)
        with self.assertRaises(ValueError):
            p.context()

    def test_exact(self):
        c = self.check("AUTH-123", authorization_id="AUTH-123")
        self.assertEqual((c.original, c.span, c.error, c.unsupported_fields), ("AUTH-123", (9, 17), None, ()))

    def test_whitespace(self):
        self.assertEqual(self.check(" ".join(LINE.split())).original, LINE)

    def test_altered(self):
        for text in ("Fabrication", "approved AUTH-123", "AUTH-12"):
            self.assertEqual(self.check(text).error, "passage_mismatch")

    def test_page(self):
        self.assertEqual(self.check(number=2).error, "passage_mismatch")
        self.assertEqual(self.check(number=3).error, "missing_page")

    def test_wrong_document(self):
        item = candidate(decision(key=B), key=B)
        with self.assertRaises(ValueError):
            g.verify_grounding(g.prepare_documents(task(A)), (item,))
        p = g.prepare_documents(task(A, B))
        self.assertEqual(g.verify_grounding(p, (item,)).checks[0].error, "passage_mismatch")
        with self.assertRaises(ValueError):
            g.verify_grounding(p, (item, item))

    def test_identifier(self):
        for value in ("AUTH-999", "AUTH-12", "123"):
            self.assertEqual(self.check(authorization_id=value).unsupported_fields, ("authorization_id",))

    def test_dates(self):
        for text, ok in [("2026-02-03", True), ("02/03/2026", True), ("03/02/2026", False),
                         ("2/3/26", False), ("2026-02-04", False)]:
            self.outputs[A] = Extraction("ok", (page(text=text),))
            c = self.check(text, issue_date=date(2026, 2, 3))
            self.assertEqual((c.error, c.unsupported_fields), (None, () if ok else ("issue_date",)))

    def test_missing_support(self):
        p = g.prepare_documents(task(A, B))
        r = g.verify_grounding(p, (candidate(decision(conditions=("Approved", "absent"))),))
        self.assertIn(f"{B}:missing_interpretation", r.gaps)
        self.assertIn(f"{A}:first:unsupported_conditions", r.gaps)
        with self.assertRaises(ValueError):
            g.verify_grounding(p, (candidate(decision()).model_copy(update={"decisions": ()}),))

    def test_contradiction(self):
        item = candidate(decision(intent="approval"), decision("Cancelled", number=2,
                         label="second", intent="cancellation"), conflicts=("Competing decisions",))
        r = g.verify_grounding(g.prepare_documents(task(A)), (item,))
        self.assertEqual(r.candidates, (item,))
        self.assertEqual([c.decision_id for c in r.checks], ["first", "second"])
        self.assertTrue(r.gaps)

    def test_literal_does_not_certify_intent(self):
        for intent in ("ambiguous", "cancellation"):
            r = g.verify_grounding(g.prepare_documents(task(A)), (candidate(decision(intent=intent)),))
            self.assertEqual(r.checks[0].original, LINE)
            self.assertEqual(r.verification_status, "unverified")
            self.assertFalse(hasattr(r, "reviewed_evidence") or hasattr(r, "clearance"))


if __name__ == "__main__":
    prepared = g.prepare_documents(task(A))
    doc, = prepared.context()
    print(A, doc.reference.source_version, doc.status, doc.digest, "pages", len(doc.pages))
    for text, expected in [("Northstar Example Health Plan", None), ("Fabricated heading", "passage_mismatch")]:
        result = g.verify_grounding(prepared, (candidate(decision(text)),))
        check, = result.checks
        print("Manual synthetic citation", check.passage.page.page_number, text, check.span,
              check.error or "literal match", result.verification_status)
        if check.error != expected:
            raise SystemExit("Unexpected grounding result")
