"""Synthetic contract checks only."""
import unittest
from datetime import date
from uuid import uuid4

from pydantic import ValidationError

from backend.contracts.a02 import A02Result, A02Task
from backend.contracts.common import AgentResult, AgentTask, EvidenceReference


def row(table, key):
    return EvidenceReference(kind="row", table=table, source_id=key, source_version="1.0")


class TestA02(unittest.TestCase):
    def setUp(self):
        self.task = A02Task(investigation_id=uuid4(), investigation_version=2,
                            parent_invocation_id=uuid4(), claim_id="CLM-811", objective="Assess")
        self.base = self.task.model_dump(exclude={"objective", "status"})
        self.refs = (row("claims", "CLM-811"), row("patients", "PAT-811"),
                     row("encounters", "ENC-0811"), row("remittances", "REM-811"),
                     EvidenceReference(kind="rule", source_version="1.0", source_id="BR01"))

    def result(self, **changes):
        values = dict(self.base, status="succeeded", summary="Synthetic assessment",
                      evidence_status="complete", evidence=self.refs,
                      business_outcome="authorization_investigation_warranted",
                      suggested_next_step="investigate_authorization")
        return A02Result(**(values | changes))

    def test_round_trip(self):
        result = self.result(patient_id="PAT-811", member_id="MEM-0811", payer_id="PAY-811",
                             plan_id="PLAN-811", facility_id="FAC-811", encounter_id="ENC-0811",
                             procedure_code="MRI-BRAIN-WO", service_date=date(2026, 1, 1),
                             submission_status="ACCEPTED_FOR_ADJUDICATION",
                             adjudication_status="DENIED", denial_category="AUTHORIZATION")
        self.assertIsInstance(self.task, AgentTask)
        self.assertIsInstance(result, AgentResult)
        for item in (self.task, result):
            self.assertEqual(type(item).model_validate_json(item.model_dump_json()), item)
        self.assertEqual(result.evidence, self.refs)
        self.assertNotEqual(result.submission_status, result.adjudication_status)
        self.assertEqual(result.parent_invocation_id, self.task.parent_invocation_id)

    def test_unknown_and_zero(self):
        result = self.result(evidence_status="incomplete", gaps=("Payment unavailable",),
                             business_outcome="undetermined", suggested_next_step="clarify_evidence",
                             expected_payment_cents=0)
        copy = A02Result.model_validate_json(result.model_dump_json())
        self.assertEqual(copy.expected_payment_cents, 0)
        self.assertIsNone(copy.paid_amount_cents)
        self.assertIsNone(copy.potential_exposure_cents)
        self.assertIsNone(copy.authorization_reference)
        with self.assertRaises(ValidationError):
            self.result(expected_payment_cents=0, potential_exposure_cents=0)

    def test_precision(self):
        amount = 2**53 + 1
        result = self.result(expected_payment_cents=amount, paid_amount_cents=0,
                             potential_exposure_cents=amount)
        self.assertEqual(A02Result.model_validate_json(result.model_dump_json())
                         .potential_exposure_cents, amount)

    def test_conflicts(self):
        result = self.result(evidence_status="conflicting", conflicts=("Payments differ",),
                             evidence=self.refs + (row("remittances", "REM-812"),),
                             business_outcome="undetermined", suggested_next_step="clarify_evidence")
        self.assertEqual(A02Result.model_validate_json(result.model_dump_json()), result)

    def test_failed_lookup(self):
        result = self.result(status="failed", error_code="source_error", evidence=(),
                             evidence_status="missing", business_outcome="undetermined",
                             suggested_next_step="retry_lookup")
        self.assertEqual(result.business_outcome, "undetermined")

    def test_invalid(self):
        for change in (dict(agent_id="A03"), dict(claim_id="../"), dict(investigation_version=0)):
            with self.subTest(change=change), self.assertRaises(ValidationError):
                A02Task(**(self.task.model_dump() | change))
        for change in (dict(agent_id="A01"), dict(patient_id="PAT-812"), dict(member_id="x"),
                       dict(billed_amount_cents=True), dict(paid_amount_cents=-1),
                       dict(expected_payment_cents=1.5), dict(confirmed_recovery_cents=10),
                       dict(authorization_exists=False), dict(suggested_next_step="invoke_A03"),
                       dict(business_outcome="approved")):
            with self.subTest(change=change), self.assertRaises(ValidationError):
                self.result(**change)

    def test_provenance(self):
        for change in (dict(evidence=(row("claims", "CLM-812"),)),
                       dict(evidence=(row("document_index", "DOC-811"),)),
                       dict(evidence=self.refs[:1], denial_category="AUTHORIZATION"),
                       dict(evidence=self.refs[1:], billed_amount_cents=0)):
            with self.subTest(change=change), self.assertRaises(ValidationError):
                self.result(**change)
