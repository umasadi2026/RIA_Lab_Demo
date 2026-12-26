"""Real WP03 validator over synthetic tool responses. No external data."""
import ast
import inspect
import unittest
from dataclasses import replace
from unittest.mock import patch
from uuid import uuid4

from backend.agents import a03
from backend.contracts.a02 import A02Result
from backend.contracts.a03 import A03Result, A03Task
from backend.contracts.common import EvidenceReference
from backend.tools import validation as v
from backend.tools.claims import Claim, ClaimResult, Provenance
from backend.tools.documents import Extraction, Page
from backend.tools.rules import Rule, RuleResult
from backend.tools.structured import (Authorization, DocumentReference, Encounter,
                                      LookupResult, Match, Patient)


def rows(*records):
    return LookupResult("ok" if records else "not_found", tuple(
        Match(r, Provenance(getattr(r, "auth_record_id", "fixture"))) for r in records))


class AuthorizationTests(unittest.TestCase):
    def setUp(self):
        self.task = A03Task(investigation_id=uuid4(), investigation_version=2,
                            parent_invocation_id=uuid4(), claim_id="CLM-853", objective="Assess")
        c = Claim("CLM-853", "ENC-0853", "MEM-0853", "PAY-853", "MRI", "2026-05-02",
                  "FAC-853", 99999, 60000, None, "2026-05-03", "SUBMITTED")
        p = Patient("PAT-853", "Test", "Fixture", "1990-01-01", c.member_id, c.payer_id, "PLAN-853")
        e = Encounter(c.encounter_id, p.patient_id, "OP", c.service_date, c.procedure_code,
                      "Scan", "X", c.facility_id, "R", "DONE")
        self.auth = Authorization("AR-853", "AUTH-853", c.member_id, c.payer_id, p.plan_id,
                                  c.procedure_code, c.facility_id, "2026-05-01", "2026-05-03",
                                  "APPROVED", "T")
        self.doc = DocumentReference("DOC-853", "PAYER_CORRESPONDENCE", c.member_id, c.payer_id,
                                     "Test", "2026-05-01", "fixture", "test")
        self.review = v.ReviewedEvidence(self.doc.document_id, 1, self.auth.authorization_id,
                                         c.member_id, c.payer_id, p.plan_id, c.procedure_code,
                                         c.facility_id, "2026-05-01", "2026-05-03", "APPROVED")
        for name, value in dict(get_claim=ClaimResult("ok", c), get_patient=rows(p),
                                get_encounter=rows(e), get_authorization=rows(self.auth),
                                find_documents=rows(), extract_pdf_text=Extraction("technical_failure")).items():
            self.enterContext(patch.object(v, name, return_value=value))
        rules = tuple(Rule(k, k, "fixture", "fixture", "1.0") for k in ("BR04","BR05","BR06","BR08"))
        self.registry = self.enterContext(patch.object(a03, "get_payer_rules",
                                                      return_value=RuleResult("ok", rules)))
        self.enterContext(patch.object(v, "validate_recovery_option", side_effect=AssertionError))

    def assess(self, **changes):
        task = self.task.model_copy(update=changes)
        result = a03.investigate_authorization(task)
        self.assertEqual(A03Result.model_validate_json(result.model_dump_json()), result)
        for key in ("task_id", "invocation_id", "parent_invocation_id", "investigation_id",
                    "investigation_version", "claim_id"):
            self.assertEqual(getattr(task, key), getattr(result, key))
        return result

    def reviewed(self, **changes):
        review = replace(self.review, **changes)
        v.get_authorization.return_value = rows()
        v.find_documents.return_value = rows(self.doc)
        page = Page(review.document_id, "fixture", 1, " ".join(str(x) for x in vars(review).values()))
        v.extract_pdf_text.return_value = Extraction("ok", (page,))
        return self.assess(reviewed=(review,))

    def test_approval_and_provenance(self):
        result = self.assess()
        self.assertEqual((result.sufficiency, result.suggested_next_step), ("sufficient", "A05"))
        self.assertEqual({e.source_id for e in result.evidence},
                         {"CLM-853","PAT-853","ENC-0853","AR-853","BR04","BR05","BR06","BR08"})
        v.get_authorization.assert_called_once_with("MEM-0853", "PAY-853")
        v.find_documents.assert_called_once_with("MEM-0853", "PAY-853")
        v.extract_pdf_text.assert_not_called()

    def test_pending_correspondence(self):
        v.find_documents.return_value = rows(self.doc)
        for auth in (rows(), rows(replace(self.auth, plan_id=None)), rows(self.auth)):
            with self.subTest(auth=auth):
                v.get_authorization.return_value = auth
                result = self.assess()
                self.assertEqual(result.pending_documents, ("DOC-853",))
                self.assertEqual((result.sufficiency, result.suggested_next_step), ("incomplete", "A04"))
                self.assertTrue(result.gaps)
        v.extract_pdf_text.assert_not_called()

    def test_conflicts_with_and_without_review(self):
        v.get_authorization.return_value = rows(self.auth, replace(
            self.auth, auth_record_id="AR-854", authorization_status="CANCELLED"))
        for docs, step in ((rows(), "human_clarification"), (rows(self.doc), "A04")):
            v.find_documents.return_value = docs
            result = self.assess()
            self.assertEqual([c.source.source_id for c in result.candidates], ["AR-853", "AR-854"])
            self.assertEqual({c.authorization_id for c in result.candidates}, {"AUTH-853"})
            self.assertTrue(result.conflicts)
            self.assertEqual((result.sufficiency, result.suggested_next_step), ("conflicting", step))

    def test_missing(self):
        v.get_authorization.return_value = rows()
        result = self.assess()
        self.assertEqual(result.evidence_status, "missing")
        self.assertEqual(result.sufficiency, "insufficient")
        self.assertEqual(result.suggested_next_step, "human_clarification")
        self.assertTrue(result.gaps)

    def test_supported_page(self):
        result = self.reviewed()
        self.assertEqual(result.sufficiency, "sufficient")
        page = result.candidates[0].source
        self.assertEqual((page.source_id, page.page_number, page.excerpt), ("DOC-853", 1, "AUTH-853"))
        v.extract_pdf_text.assert_called_once_with("DOC-853")

    def test_inapplicable_page(self):
        result = self.reviewed(facility_id="FAC-854")
        self.assertEqual(result.candidates[0].applicability, "invalid")
        self.assertEqual(result.suggested_next_step, "human_clarification")

    def test_unverified_page(self):
        v.find_documents.return_value = rows(self.doc)
        result = self.assess(reviewed=(self.review,))
        self.assertEqual(result.suggested_next_step, "A04")
        self.assertFalse(any(r.kind == "page" for r in result.evidence))

    def test_mismatches(self):
        for key, value in dict(member_id="MEM-0854", payer_id="PAY-854", plan_id="PLAN-854",
                               procedure_code="OTHER", facility_id="FAC-854",
                               effective_start_date="2026-05-03", effective_end_date="2026-05-01").items():
            with self.subTest(field=key):
                v.get_authorization.return_value = rows(replace(self.auth, **{key: value}))
                result = self.assess()
                self.assertEqual(result.authorization_outcome, "invalid")
                self.assertEqual(result.suggested_next_step, "human_clarification")

    def test_technical(self):
        for name in ("get_authorization", "find_documents"):
            with patch.object(v, name, return_value=LookupResult("technical_failure", error="private")):
                result = self.assess()
                self.assertEqual((result.status, result.sufficiency), ("failed", "technical_failure"))
                self.assertEqual(result.evidence_status, "incomplete")
                self.assertNotIn("private", result.model_dump_json())

    def test_input(self):
        with self.assertRaises(ValueError):
            self.assess(investigation_version=0)
        with self.assertRaises(ValueError):
            self.assess(reviewed=(replace(self.review, page_number=0),))
        v.get_claim.assert_not_called()

    def test_early_stop(self):
        v.get_encounter.return_value = rows()
        result = self.assess()
        self.assertEqual(result.error_code, "linked_context_unavailable")
        self.assertFalse(result.correspondence_checked)
        v.find_documents.assert_not_called()

    def test_unavailable_registry(self):
        self.registry.return_value = RuleResult("technical_failure")
        self.assertEqual(self.assess().suggested_next_step, "controlled_error")

    def test_upstream(self):
        prior = A02Result(investigation_id=self.task.investigation_id, investigation_version=1,
                          invocation_id=uuid4(), task_id=uuid4(), claim_id=self.task.claim_id,
                          status="succeeded", summary="Fixture", evidence_status="complete",
                          evidence=(EvidenceReference(kind="row", table="remittances",
                                                      source_id="REM-853", source_version="1.0"),),
                          adjudication_status="DENIED", denial_category="AUTHORIZATION",
                          business_outcome="authorization_investigation_warranted",
                          suggested_next_step="investigate_authorization")
        for change in (dict(adjudication_status="PAID"), dict(investigation_id=uuid4()),
                       dict(suggested_next_step="stop")):
            with self.assertRaises(ValueError):
                self.assess(upstream=prior.model_copy(update=change))
        v.get_claim.assert_not_called()
        self.assertEqual(self.assess(upstream=prior).sufficiency, "sufficient")
        v.get_claim.assert_called_once()
        claim = EvidenceReference(kind="row", table="claims", source_id=self.task.claim_id,
                                  source_version="1.0")
        wrong = prior.model_copy(update=dict(evidence=prior.evidence + (claim,), payer_id="PAY-854"))
        self.assertEqual(self.assess(upstream=wrong).suggested_next_step, "controlled_error")

    def assert_rejected(self, validation, **changes):
        with patch.object(a03, "validate_authorization", return_value=validation):
            result = self.assess(**changes)
        self.assertEqual((result.status, result.suggested_next_step), ("failed", "controlled_error"))
        self.assertNotEqual(result.sufficiency, "sufficient")

    def test_safety_required_checks(self):
        good = v.validate_authorization(self.task.claim_id)
        for i, check in enumerate(good.checks):
            with self.subTest(removed=i, field=check.field):
                self.assert_rejected(replace(good, checks=good.checks[:i] + good.checks[i+1:]))

    def test_safety_descriptions_and_provenance(self):
        good = v.validate_authorization(self.task.claim_id)
        for i, change in (
                (0, dict(source=good.checks[0].source.replace("PAT-853", "PAT-854"))),
                (1, dict(reason="Matched FAC-854")), (5, dict(reason="Review correspondence")),
                (5, dict(source="document_index/DOC-853")),
                (6, dict(reason="Matched MEM-0854")), (6, dict(field="unexpected")),
                (7, dict(status="unknown")), (-1, dict(reason="CANCELLED")),
                (-2, dict(reason="Inclusive check 2026-05-03 <= 2026-05-02 <= 2026-05-04")),
                (-2, dict(reason="unchecked")), (-1, dict(status="invalid"))):
            checks = list(good.checks)
            checks[i] = replace(checks[i], **change)
            with self.subTest(index=i, change=change):
                self.assert_rejected(replace(good, checks=tuple(checks)))

    def test_safety_envelope(self):
        good = v.validate_authorization(self.task.claim_id)
        for bad in (None, replace(good, checks=(None,)), replace(good, rules=("BR04", "BR05")),
                    replace(good, status="unexpected"), replace(good, status="incomplete"),
                    replace(good, checks=good.checks + (v.Check("extra", "valid", "OK", "other"),)),
                    replace(good, checks=good.checks + (good.checks[5],))):
            with self.subTest(value=type(bad).__name__):
                self.assert_rejected(bad)

    def test_safety_review_coverage(self):
        good = v.validate_authorization(self.task.claim_id)
        self.assert_rejected(good, reviewed=(self.review,))
        self.reviewed()
        page = v.validate_authorization(self.task.claim_id, (self.review,))
        self.assert_rejected(page, reviewed=(replace(self.review, authorization_status="CANCELLED"),))
        self.assert_rejected(page, reviewed=(self.review, replace(self.review, page_number=2)))
        self.assert_rejected(replace(page, checks=page.checks + (good.checks[5],)), reviewed=(self.review,))

    def test_safety_valid_repeated_rows(self):
        v.get_authorization.return_value = rows(self.auth, replace(self.auth, auth_record_id="AR-854"))
        result = self.assess()
        self.assertEqual(result.sufficiency, "sufficient")
        self.assertEqual(len(result.candidates), 2)
        good = v.validate_authorization(self.task.claim_id)
        checks = list(good.checks)
        checks[-2] = replace(checks[-2], reason="Inclusive check 2026-05-02 <= 2026-05-02 <= 2026-05-03")
        self.assert_rejected(replace(good, checks=tuple(checks)))

    def test_safety_supported_combined_review(self):
        self.reviewed()
        v.get_authorization.return_value = rows(self.auth)
        result = self.assess(reviewed=(self.review,))
        self.assertEqual(result.suggested_next_step, "A05")
        self.assertEqual([c.source.kind for c in result.candidates], ["row", "page"])

    def test_safety_unresolved_status_mismatch(self):
        v.find_documents.return_value = rows(self.doc)
        pending = v.validate_authorization(self.task.claim_id)
        self.assert_rejected(replace(pending, status="valid", authorization_id=self.auth.authorization_id))
        self.assert_rejected(replace(pending, authorization_id=self.auth.authorization_id))

    def test_tool_boundary(self):
        tree = ast.parse(inspect.getsource(a03))
        calls = {n.func.id for n in ast.walk(tree) if isinstance(n, ast.Call)
                 and isinstance(n.func, ast.Name)}
        self.assertFalse(calls & {"validate_recovery_option", "investigate_claim", "extract_pdf_text"})
        self.assertFalse(any(n.module.startswith("backend.agents") for n in ast.walk(tree)
                             if isinstance(n, ast.ImportFrom)))
