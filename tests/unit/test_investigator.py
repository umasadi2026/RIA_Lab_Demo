"""Isolated A02 fixtures. No source or runtime database required."""
import ast
from dataclasses import replace
import inspect
import unittest
from unittest.mock import patch
from uuid import uuid4

from backend.agents import a02
from backend.contracts.a02 import A02Result, A02Task
from backend.tools.claims import Claim, ClaimResult, Provenance
from backend.tools.rules import Rule, RuleResult
from backend.tools.structured import Encounter, LookupResult, Match, Patient, Remittance
from backend.tools.validation import Definition


def rule(key):
    condition = ("max(0, expected_payment_cents - paid_amount_cents) >= 50000"
                 if key == "BR02" else "fixture")
    return Rule(key, key, condition, "fixture", "1.0")


class Investigator(unittest.TestCase):
    def setUp(self):
        self.task = A02Task(investigation_id=uuid4(), investigation_version=3,
                            parent_invocation_id=uuid4(), claim_id="CLM-845", objective="Assess")
        self.claim = Claim("CLM-845", "ENC-0845", "MEM-0845", "PAY-845", "MRI",
                           "2026-01-01", "FAC-845", 100000, 70001, None, "2026-01-02",
                           "ACCEPTED_FOR_ADJUDICATION")
        self.patient = Patient("PAT-845", "Test", "Fixture", "1990-01-01", "MEM-0845",
                               "PAY-845", "PLAN-845")
        self.encounter = Encounter("ENC-0845", "PAT-845", "OP", "2026-01-01", "MRI",
                                   "Scan", "PRV-845", "FAC-845", "Test", "DONE")
        self.remit = Remittance("REM-845", "CLM-845", "PAY-845", "2026-01-03",
                                "DENIED", "AUTHORIZATION", "Fixture", 20001, 0)
        for name in ("get_claim", "get_patient", "get_encounter", "get_remittance",
                     "get_payer_rules", "get_denial_definition"):
            setattr(self, name, self.enterContext(patch.object(a02, name, autospec=True)))
        self.get_payer_rules.side_effect = lambda key: RuleResult("ok", (rule(key),))
        self.get_denial_definition.return_value = Definition("ok", rule("BR01"))
        self.get_claim.return_value = ClaimResult("ok", self.claim, Provenance("CLM-845"))
        self.rows(self.get_patient, "patients", "patient_id", self.patient)
        self.rows(self.get_encounter, "encounters", "encounter_id", self.encounter)
        self.rows(self.get_remittance, "remittances", "remittance_id", self.remit)

    def rows(self, tool, table, key, *records):
        tool.return_value = LookupResult("ok", tuple(
            Match(r, Provenance(getattr(r, key), table, key)) for r in records))

    def assess(self):
        result = a02.investigate_claim(self.task)
        self.assertEqual(A02Result.model_validate_json(result.model_dump_json()), result)
        for key, value in self.task.model_dump(exclude={"objective", "status"}).items():
            self.assertEqual(getattr(result, key), value)
        return result

    def test_threshold_and_provenance(self):
        result = self.assess()
        self.assertEqual(result.status, "succeeded")
        self.assertEqual(result.suggested_next_step, "investigate_authorization")
        self.assertEqual(result.potential_exposure_cents, 50000)
        self.assertIsNone(result.authorization_reference)
        self.assertEqual(result.submission_status, self.claim.claim_status)
        self.assertEqual(result.adjudication_status, "DENIED")
        self.assertEqual([r.source_id for r in result.evidence],
                         ["CLM-845", "PAT-845", "ENC-0845", "REM-845", "BR01", "BR02"])
        self.get_patient.assert_called_once_with("MEM-0845")
        self.get_encounter.assert_called_once_with("ENC-0845")
        self.get_remittance.assert_called_once_with("CLM-845")
        self.get_denial_definition.assert_called_once_with("AUTHORIZATION")

    def test_paid(self):
        self.rows(self.get_remittance, "remittances", "remittance_id",
                  replace(self.remit, adjudication_status="PAID", denial_category=None,
                          paid_amount_cents=70001))
        result = self.assess()
        self.assertEqual(result.potential_exposure_cents, 0)
        self.assertEqual(result.suggested_next_step, "stop")
        self.get_denial_definition.assert_not_called()

    def test_below_threshold(self):
        self.rows(self.get_remittance, "remittances", "remittance_id",
                  replace(self.remit, paid_amount_cents=20002))
        self.assertEqual(self.assess().suggested_next_step, "stop")

    def test_not_found(self):
        self.get_claim.return_value = ClaimResult("not_found")
        result = self.assess()
        self.assertEqual((result.status, result.business_outcome), ("succeeded", "claim_not_found"))
        self.get_patient.assert_not_called()

    def test_missing_rows(self):
        for tool in (self.get_patient, self.get_encounter, self.get_remittance):
            with self.subTest(tool=tool), patch.object(tool, "return_value", LookupResult("not_found")):
                result = self.assess()
                self.assertEqual(result.evidence_status, "incomplete")
                self.assertEqual(result.business_outcome, "undetermined")
                if tool is self.get_remittance:
                    self.assertIsNone(result.potential_exposure_cents)

    def test_links(self):
        self.rows(self.get_patient, "patients", "patient_id", replace(self.patient, payer_id="PAY-123"))
        self.rows(self.get_encounter, "encounters", "encounter_id",
                  replace(self.encounter, patient_id="PAT-123", procedure_code="OTHER"))
        self.rows(self.get_remittance, "remittances", "remittance_id",
                  replace(self.remit, claim_id="CLM-123"))
        result = self.assess()
        self.assertEqual(len(result.conflicts), 4)
        self.assertIsNone(result.paid_amount_cents)
        self.assertEqual(result.suggested_next_step, "clarify_evidence")

    def test_competing_rows(self):
        self.rows(self.get_remittance, "remittances", "remittance_id", self.remit,
                  replace(self.remit, remittance_id="REM-846", adjudication_status="PAID"))
        result = self.assess()
        self.assertEqual(result.evidence_status, "conflicting")
        self.assertIsNone(result.adjudication_status)
        self.assertEqual([r.source_id for r in result.evidence if r.table == "remittances"],
                         ["REM-845", "REM-846"])

    def test_unknown_denial(self):
        self.rows(self.get_remittance, "remittances", "remittance_id",
                  replace(self.remit, denial_category="UNKNOWN"))
        self.get_denial_definition.return_value = Definition("unsupported")
        result = self.assess()
        self.assertEqual(result.denial_category, "UNKNOWN")
        self.assertEqual(result.business_outcome, "undetermined")

    def test_unknown_vs_zero(self):
        for paid, expected in ((None, None), (0, 70001)):
            self.rows(self.get_remittance, "remittances", "remittance_id",
                      replace(self.remit, paid_amount_cents=paid))
            result = self.assess()
            self.assertEqual(result.potential_exposure_cents, expected)
            self.assertEqual(result.paid_amount_cents, paid)
        self.get_claim.return_value = ClaimResult("ok", replace(self.claim, expected_payment_cents=None),
                                                  Provenance("CLM-845"))
        self.assertIsNone(self.assess().potential_exposure_cents)

    def test_failure(self):
        self.get_remittance.return_value = LookupResult("technical_failure", error="sensitive")
        result = self.assess()
        self.assertEqual((result.status, result.suggested_next_step), ("failed", "retry_lookup"))
        self.assertNotIn("sensitive", result.model_dump_json())

    def test_invalid_source_and_concurrent_failure(self):
        self.get_claim.return_value = ClaimResult("ok", replace(self.claim, payer_id="bad"),
                                                  Provenance("CLM-845"))
        self.assertEqual(self.assess().status, "blocked")
        self.get_encounter.return_value = LookupResult("technical_failure")
        self.assertEqual(self.assess().status, "failed")

    def test_paid_with_denial(self):
        self.rows(self.get_remittance, "remittances", "remittance_id",
                  replace(self.remit, adjudication_status="PAID"))
        result = self.assess()
        self.assertEqual(result.evidence_status, "conflicting")
        self.assertEqual(result.business_outcome, "undetermined")

    def test_invalid_registry(self):
        self.get_payer_rules.side_effect = None
        self.get_payer_rules.return_value = RuleResult("not_found")
        self.assertEqual(self.assess().status, "failed")

    def test_only_authorized_tools(self):
        tree = ast.parse(inspect.getsource(a02))
        imports = {alias.name for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)
                   and node.module.startswith("backend.tools") for alias in node.names}
        self.assertEqual(imports, {"get_claim", "get_patient", "get_encounter", "get_remittance",
                                   "get_denial_definition", "get_payer_rules", "calculate_exposure"})
