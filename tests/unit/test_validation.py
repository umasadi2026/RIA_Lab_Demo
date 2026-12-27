import json
import unittest
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from backend.tools import sources, validation as v
from backend.tools.claims import Claim, ClaimResult, Provenance
from backend.tools.documents import Extraction, Page
from backend.tools.structured import (Authorization, DocumentReference, Encounter,
                                      LookupResult, Match, Patient, Remittance)


def rows(*records):
    return LookupResult("ok" if records else "not_found", tuple(
        Match(row, Provenance(row.auth_record_id if isinstance(row, Authorization) else "fixture"))
        for row in records))


class ValidationTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(patch.object(sources, "_ROOT", root))
        self.registry = root / "data/registries/business_rules.json"
        self.registry.parent.mkdir(parents=True)
        self.registry.write_text(json.dumps(dict(
            version="1.0", policy_id="POL-001", policy_document_id="DOC-005",
            exposure_formula="max(0, expected_payment_cents - paid_amount_cents)",
            min_exposure_cents=50000, human_approval_required_for_mock_correction=True,
            rules=[dict(id="BR01", name="Fixture definition",
                        condition="adjudication_status=DENIED and denial_category=AUTHORIZATION",
                        action="Consider investigation"),
                   dict(id="BR02", name="Exposure threshold",
                        condition="max(0, expected_payment_cents - paid_amount_cents) >= 50000",
                        action="Check eligibility")])))

        self.c = Claim("CLM-872", "ENC-8721", "MEM-8123", "PAY-001", "MRI-BRAIN-WO",
                       "2027-01-02", "FAC-001", 99999, 50000, None, "2027-01-03", "TEST")
        self.e = Encounter(self.c.encounter_id, "P1", "OUTPATIENT", self.c.service_date,
                           self.c.procedure_code, "Test", "X", self.c.facility_id, "R", "COMPLETED")
        self.p = Patient("P1", "Test", "Name", "1999-01-01", self.c.member_id,
                         self.c.payer_id, "PLAN-001")
        self.a = Authorization("A1", "AUTH-9876", self.c.member_id, self.c.payer_id,
                               self.p.plan_id, self.c.procedure_code, self.c.facility_id,
                               "2027-01-01", "2027-01-03", "APPROVED", "T")
        self.r = Remittance("R1", self.c.claim_id, self.c.payer_id, "2027-01-05",
                            "DENIED", "AUTHORIZATION", "test", 0, 0)
        self.doc = DocumentReference("DOC-001", "PAYER_CORRESPONDENCE", self.c.member_id,
                                     self.c.payer_id, "Test", "2027-01-01", "x", "test")
        self.review = v.ReviewedEvidence(
            self.doc.document_id, 1, self.a.authorization_id, self.a.member_id,
            self.a.payer_id, self.a.plan_id, self.a.procedure_code, self.a.facility_id,
            self.a.effective_start_date, self.a.effective_end_date, "APPROVED")
        self.action = "mock_corrected_claim"
        for name, value in {
            "get_claim": ClaimResult("ok", self.c), "get_patient": rows(self.p),
            "get_encounter": rows(self.e), "get_remittance": rows(self.r),
            "get_authorization": rows(self.a), "find_documents": rows(),
            "extract_pdf_text": Extraction("ok", (Page("DOC-005", "policy", 1, "POL-001"),))
        }.items():
            self.enterContext(patch.object(v, name, return_value=value))

    def test_valid_boundaries(self):
        for field in ("effective_start_date", "effective_end_date"):
            v.get_authorization.return_value = rows(replace(self.a, **{field: self.c.service_date}))
            result = v.validate_authorization(self.c.claim_id)
            self.assertEqual(result.status, "valid")
            self.assertEqual(result.authorization_id, self.a.authorization_id)
            self.assertTrue(any(c.source == "authorizations/A1" for c in result.checks))

    def test_mismatch(self):
        for field in ("member_id", "payer_id", "plan_id", "procedure_code", "facility_id"):
            with self.subTest(field=field):
                v.get_authorization.return_value = rows(replace(self.a, **{field: "OTHER"}))
                result = v.validate_authorization(self.c.claim_id)
                self.assertEqual(result.status, "invalid")
                self.assertTrue(any(c.field == field and c.status == "invalid" for c in result.checks))

    def test_date_status(self):
        for row in [replace(self.a, effective_start_date="2027-01-03"),
                    replace(self.a, effective_end_date="2027-01-01"),
                    replace(self.a, authorization_status="CANCELLED")]:
            v.get_authorization.return_value = rows(row)
            self.assertEqual(v.validate_authorization(self.c.claim_id).status, "invalid")

    def test_missing(self):
        for candidates in [rows(), rows(replace(self.a, effective_end_date=None)),
                           rows(replace(self.a, authorization_status="UNKNOWN")),
                           rows(replace(self.a, authorization_id=""))]:
            v.get_authorization.return_value = candidates
            self.assertEqual(v.validate_authorization(self.c.claim_id).status, "incomplete")

    def test_context_conflict(self):
        v.get_encounter.return_value = rows(replace(self.e, service_date="2027-01-03"))
        self.assertEqual(v.validate_authorization(self.c.claim_id).status, "conflicting")

    def test_status_conflict(self):
        cancel = replace(self.a, auth_record_id="A2", authorization_status="CANCELLED")
        for candidates in [rows(self.a, cancel), rows(cancel, self.a)]:
            v.get_authorization.return_value = candidates
            result = v.validate_authorization(self.c.claim_id)
            self.assertEqual(result.status, "conflicting")
            self.assertIsNone(result.authorization_id)
            self.assertEqual(v.validate_recovery_option(self.c.claim_id, self.action).status,
                             "clarification_required")

    def test_br05(self):
        v.find_documents.return_value = rows(self.doc)
        self.assertEqual(v.validate_authorization(self.c.claim_id).status, "incomplete")
        self.assertEqual(v.validate_recovery_option(self.c.claim_id, self.action).status,
                         "clarification_required")
        self.assertEqual(v.validate_authorization(self.c.claim_id, (self.review,)).status,
                         "incomplete")

    def test_document_evidence(self):
        v.find_documents.return_value = rows(self.doc)
        for status in ("APPROVED", "CANCELLED"):
            review = replace(self.review, authorization_status=status)
            text = " ".join(map(str, vars(review).values()))
            v.extract_pdf_text.return_value = Extraction("ok", (Page("DOC-001", "x", 1, text),))
            v.get_authorization.return_value = rows() if status == "APPROVED" else rows(self.a)
            result = v.validate_authorization(self.c.claim_id, (review,))
            self.assertEqual(result.status, "valid" if status == "APPROVED" else "conflicting")
            self.assertTrue(any("DOC-001.pdf p.1" in c.source for c in result.checks))

    def test_multiple_references(self):
        for alternative in ("APPROVED", "CANCELLED"):
            other = replace(self.a, auth_record_id="A2", authorization_id="AUTH-9877",
                            authorization_status=alternative)
            v.get_authorization.return_value = rows(self.a, other)
            result = v.validate_authorization(self.c.claim_id)
            self.assertEqual(result.status, "incomplete")
            self.assertIsNone(result.authorization_id)

    def test_denial(self):
        result = v.get_denial_definition("AUTHORIZATION")
        self.assertEqual(result.rule.name, "Fixture definition")
        self.assertEqual(result.rule.id, "BR01")
        self.assertEqual(v.get_denial_definition("OTHER").status, "unsupported")
        self.assertEqual(v.get_denial_definition("").status, "invalid_input")
        self.registry.unlink()
        self.assertEqual(v.get_denial_definition("AUTHORIZATION").status, "technical_failure")

    def test_threshold_consistency(self):
        registry = json.loads(self.registry.read_text())
        br01, br02 = registry["rules"]
        formula = registry["exposure_formula"]
        for changes in [
            dict(min_exposure_cents=0), dict(min_exposure_cents=50001),
            dict(rules=[br01]), dict(rules=[br01, br02, br02]),
            dict(rules=[br01, dict(br02, condition=f"{formula} > 50000")]),
            dict(exposure_formula="paid_amount_cents"),
            dict(exposure_formula="paid_amount_cents",
                 rules=[br01, dict(br02, condition="paid_amount_cents >= 50000")]),
        ]:
            with self.subTest(changes=changes):
                self.registry.write_text(json.dumps(registry | changes))
                result = v.validate_recovery_option(self.c.claim_id, self.action)
                self.assertEqual(result.status, "clarification_required")
                self.assertTrue(result.human_approval_required)

    def test_alternative_minimum(self):
        registry = json.loads(self.registry.read_text())
        registry["min_exposure_cents"] = 49999
        registry["rules"][1]["condition"] = registry["exposure_formula"] + " >= 49999"
        self.registry.write_text(json.dumps(registry))
        for paid, status in [(2, "unsupported"), (1, "supported")]:
            with self.subTest(paid=paid):
                v.get_remittance.return_value = rows(replace(self.r, paid_amount_cents=paid))
                self.assertEqual(v.validate_recovery_option(self.c.claim_id, self.action).status,
                                 status)

    def test_policy_identity(self):
        page = v.extract_pdf_text.return_value.pages[0]
        for candidate in [None, replace(page, text=None),
                          *(replace(page, page_number=n) for n in (None, 0, -1, True, "1", 1.0, 2)),
                          *(replace(page, document_id=d) for d in (None, "", "bad", "DOC-002"))]:
            with self.subTest(candidate=candidate):
                v.extract_pdf_text.return_value = Extraction("ok", (candidate, page))
                result = v.validate_recovery_option(self.c.claim_id, self.action)
                self.assertEqual(result.status, "clarification_required")
                self.assertTrue(result.human_approval_required)
                self.assertEqual(result.validation.status, "valid")
                self.assertIn("BR07", result.sources)
                self.assertFalse(any(".pdf" in ref for ref in result.sources))

    def test_supported(self):
        result = v.validate_recovery_option(self.c.claim_id, self.action)
        self.assertEqual(result.status, "supported")
        self.assertTrue(result.human_approval_required)
        self.assertIn("BR09", result.sources)
        self.assertIn("DOC-005.pdf p.1 POL-001", result.sources)

    def test_unsupported(self):
        for action in ["submit", "pay", "appeal", ""]:
            self.assertEqual(v.validate_recovery_option(self.c.claim_id, action).status, "unsupported")
        for row in [replace(self.r, adjudication_status="PAID"),
                    replace(self.r, denial_category="OTHER"), replace(self.r, paid_amount_cents=1)]:
            v.get_remittance.return_value = rows(row)
            self.assertEqual(v.validate_recovery_option(self.c.claim_id, self.action).status,
                             "unsupported")

    def test_previous_reference(self):
        v.get_claim.return_value = ClaimResult("ok", replace(self.c, authorization_reference="X"))
        self.assertEqual(v.validate_recovery_option(self.c.claim_id, self.action).status, "unsupported")

    def test_gaps(self):
        for value in [rows(), rows(self.r, self.r), rows(replace(self.r, paid_amount_cents=None))]:
            v.get_remittance.return_value = value
            self.assertEqual(v.validate_recovery_option(self.c.claim_id, self.action).status,
                             "clarification_required")
        v.get_remittance.return_value = rows(self.r)
        v.extract_pdf_text.return_value = Extraction("technical_failure")
        self.assertEqual(v.validate_recovery_option(self.c.claim_id, self.action).status,
                         "clarification_required")
