"""Synthetic WP04A contract tests. No database, model or evaluation calls."""
import unittest
from datetime import UTC, datetime, timedelta, timezone
from uuid import UUID, uuid4

from pydantic import ValidationError

from backend.contracts import (
    AgentResult, AgentTask, EvaluationCase, EvaluationResult, EvidenceReference,
    HumanFeedback, HumanReviewDecision, InvestigationState, TraceEvent,
)


class ContractTests(unittest.TestCase):
    def setUp(self):
        self.row = EvidenceReference(kind="row", table="claims", source_id="CLM-882",
                                     source_version="1.0")
        self.page = EvidenceReference(kind="page", source_id="DOC-888", source_version="1.0",
                                      page_number=2, excerpt="Synthetic excerpt")
        self.model = EvidenceReference(**{**self.page.model_dump(), "origin": "model_extracted"})
        self.state = InvestigationState(claim_id="CLM-882", investigation_version=3,
                                        evidence_version=2, status="blocked", evidence_status="missing")
        self.ids = dict(investigation_id=self.state.investigation_id, investigation_version=3)
        self.task = AgentTask(**self.ids, agent_id="A03", claim_id="CLM-882", objective="Check source")
        self.link = dict(investigation_id=self.state.investigation_id, agent_id="A03",
                         task_id=self.task.task_id, invocation_id=self.task.invocation_id)
        self.result = AgentResult(**self.link, status="blocked", summary="Resolve discrepancy",
                                  evidence_status="conflicting", conflicts=("Two source values",),
                                  evidence=(self.row, self.page), paid_amount_cents=0)
        now = datetime.now(UTC)
        self.event = TraceEvent(**self.link, kind="tool", status="succeeded",
                                attempt_id=uuid4(), timestamp=now, duration_ms=0)
        review = dict(**self.ids, evidence_version=2, reviewer_id="reviewer-17",
                      timestamp=now, evidence=(self.page,), recommendation_version=4)
        self.decision = HumanReviewDecision(**review, request_id=uuid4(), reason="Source checked",
                                            review_type="recovery_approval", decision="approve")
        self.feedback = HumanFeedback(**review, decision_id=self.decision.decision_id,
                                      comment="Verify synthetic fixture")
        self.case = EvaluationCase(case_id=uuid4(), claim_id="CLM-882", source_version="1.0")
        self.score = EvaluationResult(case_id=self.case.case_id, run_id=uuid4(), rubric_version="1.0",
                                      timestamp=now, mode="synthetic", outcome="PASS",
                                      invocation_id=self.task.invocation_id)
        self.samples = (self.task, self.result, self.row, self.state, self.event,
                        self.decision, self.feedback, self.case, self.score)

    def change(self, sample, **changes):
        return type(sample).model_validate({**sample.model_dump(), **changes})

    def reject(self, sample, **changes):
        with self.assertRaises(ValidationError):
            self.change(sample, **changes)

    def test_round_trip_all(self):
        for sample in self.samples:
            with self.subTest(contract=type(sample).__name__):
                cls = type(sample)
                self.assertEqual(cls.model_validate_json(sample.model_dump_json()), sample)
                self.assertFalse(cls.model_json_schema()["additionalProperties"])

    def test_required_fields(self):
        for sample in self.samples:
            cls = type(sample)
            for name, field in cls.model_fields.items():
                if field.is_required():
                    with self.subTest(contract=cls.__name__, field=name):
                        data = sample.model_dump()
                        del data[name]
                        with self.assertRaises(ValidationError):
                            cls.model_validate(data)

    def test_unique_ids(self):
        state = InvestigationState(claim_id="CLM-882", investigation_version=1,
                                   evidence_version=1, status="pending", evidence_status="missing")
        self.assertNotEqual(self.state.investigation_id, state.investigation_id)
        child = AgentTask(**self.ids, agent_id="A04", claim_id="CLM-882",
                          objective="Check page", parent_invocation_id=self.task.invocation_id)
        self.assertNotEqual(child.invocation_id, child.parent_invocation_id)
        self.assertEqual(child.parent_invocation_id, self.event.invocation_id)
        self.reject(child, parent_invocation_id=child.invocation_id)

    def test_invalid_ids_and_versions(self):
        self.reject(self.task, investigation_id=UUID(int=0))
        self.reject(self.task, claim_id="../bad")
        self.reject(self.task, invocation_id="wrong")
        self.reject(self.task, agent_id="A06")
        self.reject(self.state, investigation_version=0)
        self.reject(self.state, evidence_version=True)
        for sample in self.samples:
            self.reject(sample, schema_version="2.0")

    def test_status_and_time(self):
        for sample in (self.task, self.result, self.state, self.event):
            self.reject(sample, status="unknown")
        self.reject(self.event, duration_ms=-1)
        self.reject(self.event, timestamp=datetime(2025, 1, 1))
        offset = timezone(timedelta(hours=3))
        event = self.change(self.event, timestamp=datetime(2025, 1, 1, tzinfo=offset))
        self.assertEqual(event.timestamp, datetime(2024, 12, 31, 21, tzinfo=UTC))

    def test_closed_payloads(self):
        for sample in self.samples:
            self.reject(sample, expected_answer="synthetic")
            self.reject(sample, private_reasoning="synthetic")
        self.reject(self.task, objective="   ")
        self.reject(self.result, evidence=({**self.row.model_dump(), "answer_key": "x"},))

    def test_source_locators(self):
        self.reject(self.page, page_number=0)
        self.reject(self.page, excerpt=" ")
        self.reject(self.page, source_id="/tmp/example")
        self.reject(self.row, table=None)
        self.reject(self.row, source_id="REM-883")
        self.reject(self.row, page_number=1)
        rule = EvidenceReference(kind="rule", source_version="1.0", source_id="BR05")
        self.assertEqual(rule.source_version, "1.0")
        self.reject(rule, table="patients")

    def test_conflicts_and_nulls(self):
        restored = AgentResult.model_validate_json(self.result.model_dump_json())
        self.assertEqual(restored.conflicts, ("Two source values",))
        self.assertEqual(restored.evidence, (self.row, self.page))
        self.assertEqual(restored.paid_amount_cents, 0)
        self.assertIsNone(restored.expected_payment_cents)
        self.assertIsNone(restored.potential_exposure_cents)
        self.reject(restored, conflicts=())
        self.reject(restored, evidence_status="complete")
        self.reject(self.state, evidence_status="complete")

    def test_cent_precision(self):
        large = 2**53 + 1
        state = self.change(self.state, expected_payment_cents=large)
        self.assertEqual(InvestigationState.model_validate_json(
            state.model_dump_json()).expected_payment_cents, large)
        for value in (-1, 0.5, True, "100"):
            self.reject(self.result, potential_exposure_cents=value)

    def test_review_versions(self):
        self.reject(self.decision, evidence_version=0)
        self.reject(self.decision, recommendation_version=None)
        self.reject(self.decision, reviewer_id="")
        self.reject(self.decision, reason=" ")
        self.reject(self.decision, supersedes_id=self.decision.decision_id)
        self.reject(self.decision, evidence=())

    def test_clarification(self):
        review = self.change(self.decision, review_type="evidence_clarification",
                             decision="clarify", recommendation_version=None)
        self.assertIsNone(review.recommendation_version)
        self.reject(review, evidence=())
        self.reject(review, decision="approve")
        self.reject(self.decision, decision="clarify")

    def test_model_extraction_unverified(self):
        partial = self.change(self.state, evidence_status="incomplete", evidence=(self.model,))
        self.reject(partial, evidence_status="complete")
        self.reject(self.decision, evidence=(self.model,))
        self.reject(self.decision, review_type="evidence_clarification",
                    decision="clarify", evidence=(self.model,))

    def test_reviewed_state(self):
        self.reject(self.state, review_status="approved", recommendation_version=1,
                    decision_id=self.decision.decision_id)
        self.reject(self.state, review_status="approved", recommendation_version=1,
                    evidence=(self.row,), evidence_status="complete")

    def test_feedback_separation(self):
        self.assertEqual(self.feedback.status, "candidate")
        self.reject(self.feedback, status="approved")
        self.reject(self.feedback, promote=True)
        with self.assertRaises(ValidationError):
            EvaluationCase.model_validate_json(self.feedback.model_dump_json())

    def test_outcomes(self):
        for outcome in ("PASS", "PARTIAL", "FAIL"):
            self.assertEqual(self.change(self.score, outcome=outcome).outcome, outcome)
        skipped = self.change(self.score, outcome="NOT_RUN", blocker="no_input", invocation_id=None)
        self.reject(skipped, blocker=None)
        self.reject(skipped, invocation_id=uuid4())
        self.reject(self.score, outcome="SKIP")

    def test_critical_failure(self):
        failure = self.change(self.score, outcome="FAIL", critical_failures=("approval_missing",))
        self.assertEqual(failure.critical_failures, ("approval_missing",))
        for outcome in ("PASS", "PARTIAL"):
            self.reject(failure, outcome=outcome)
