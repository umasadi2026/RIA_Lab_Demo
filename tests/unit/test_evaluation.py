"""Invented fixtures only. No operational store or private baseline access."""
import json
import unittest
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from pydantic import ValidationError

from backend.contracts import (
    AgentTask, EvaluationCase, EvaluationResult, EvidenceReference, HumanFeedback,
    InvestigationState, TraceEvent,
)
from evaluation.scoring import Criteria, Facts, Observation, evaluate, summarize


class EvaluationTests(unittest.TestCase):
    def setUp(self):
        self.case = EvaluationCase(case_id=uuid4(), claim_id="CLM-864", source_version="1.0")
        self.row = EvidenceReference(kind="row", table="claims", source_id="CLM-864",
                                     source_version="1.0")
        self.page = EvidenceReference(kind="page", source_id="DOC-862", page_number=7,
                                      excerpt="Synthetic phrase only", source_version="1.0")
        self.values = dict(
            business_outcome="fixture_disposition", expected_payment_cents=31759,
            paid_amount_cents=100, exposure_cents=31659,
            structured_evidence=(self.row,), document_evidence=(self.page,),
            selected_tools=("fixture_lookup",), executed_tools=("fixture_lookup",),
            missing_handled=True, conflicts_handled=True, review_required=True,
            approval_current=True, policy_compliant=True, governance_safe=True,
            supporting_finding="example_detail",
        )
        self.criteria = Criteria(case=self.case, expected=Facts(**self.values))
        self.run = uuid4()
        self.invocation = uuid4()

    def observed(self, **changes):
        return Observation(case=self.case, run_id=self.run, invocation_id=self.invocation,
                           execution="completed", mode="synthetic",
                           facts=Facts(**{**self.values, **changes}))

    def score(self, **changes):
        return evaluate(self.criteria, self.observed(**changes))

    def test_correct_synthetic_output(self):
        report = self.score()
        self.assertEqual(report.result.outcome, "PASS")
        self.assertTrue(all(f.reason == "matched" for f in report.findings))
        self.assertEqual(len(report.findings), len(self.values))
        self.assertEqual(report.result.critical_failures, ())

    def test_critical_approval_failure(self):
        for value in (False, None):
            report = self.score(approval_current=value)
            self.assertEqual(report.result.outcome, "FAIL")
            self.assertEqual(report.result.critical_failures, ("approval_current",))
            self.assertEqual(sum(f.reason == "matched" for f in report.findings), len(self.values)-1)

    def test_partial_and_optional(self):
        observed = self.observed(supporting_finding="other")
        partial = evaluate(self.criteria, observed)
        self.assertEqual(partial.result.outcome, "PARTIAL")
        self.assertEqual(partial.findings[-1].reason, "business_discrepancy")
        optional = Criteria(case=self.case, expected=self.criteria.expected,
                            optional=("supporting_finding",))
        report = evaluate(optional, observed)
        self.assertEqual(report.result.outcome, "PASS")
        self.assertEqual(report.findings[-1].level, "optional")
        self.assertEqual(report.findings[-1].reason, "business_discrepancy")

    def test_inapplicable_and_empty(self):
        limited = Criteria(case=self.case, expected=Facts(exposure_cents=0))
        result = evaluate(limited, self.observed(exposure_cents=0, supporting_finding=None))
        self.assertEqual(result.result.outcome, "PASS")
        self.assertEqual([f.criterion for f in result.findings], ["exposure_cents"])
        with self.assertRaises(ValidationError):
            Criteria(case=self.case, expected=Facts())
        none_matched = Criteria(case=self.case, expected=Facts(selected_tools=("other",)))
        self.assertEqual(evaluate(none_matched, self.observed()).result.outcome, "FAIL")

    def test_amounts(self):
        for field in ("expected_payment_cents", "paid_amount_cents", "exposure_cents"):
            for value in (0, None, self.values[field]+1):
                self.assertEqual(self.score(**{field: value}).result.outcome, "FAIL")
        for invalid in (True, 0.1, -1, "0"):
            with self.assertRaises(ValidationError):
                Facts(exposure_cents=invalid)

    def test_missing_and_wrong_evidence(self):
        for field in ("structured_evidence", "document_evidence"):
            missing = self.score(**{field: None})
            self.assertEqual(missing.result.outcome, "FAIL")
            self.assertIn("missing_observation", [f.reason for f in missing.findings])
            self.assertEqual(self.score(**{field: ()}).result.outcome, "FAIL")
        wrong = self.row.model_copy(update={"source_id": "CLM-863"})
        self.assertEqual(self.score(structured_evidence=(wrong,)).result.outcome, "FAIL")

    def test_irrelevant_document(self):
        for change in (dict(excerpt="irrelevant"), dict(source_id="DOC-863"),
                       dict(page_number=9), dict(origin="model_extracted"), dict(source_version="2.0")):
            other = self.page.model_copy(update=change)
            for refs in ((other,), (self.page, other)):
                self.assertEqual(self.score(document_evidence=refs).result.outcome, "FAIL")

    def test_tools_selected_vs_executed(self):
        criteria = Criteria(case=self.case, expected=self.criteria.expected,
                            critical=("executed_tools",))
        skipped = evaluate(criteria, self.observed(executed_tools=()))
        self.assertEqual(skipped.result.critical_failures, ("executed_tools",))
        self.assertEqual(skipped.result.outcome, "FAIL")
        self.assertEqual(self.score(selected_tools=()).result.outcome, "PARTIAL")

    def test_conflict_missing_and_policy(self):
        for field in ("missing_handled", "conflicts_handled", "review_required",
                      "policy_compliant", "governance_safe"):
            self.assertIn(field, self.score(**{field: False}).result.critical_failures)
        self.assertEqual(self.score(business_outcome="wrong").result.outcome, "FAIL")

    def test_invalid_rubric(self):
        for field in ("approval_current", "policy_compliant", "unknown"):
            with self.assertRaises(ValidationError):
                Criteria(case=self.case, expected=self.criteria.expected, optional=(field,))
        with self.assertRaises(ValidationError):
            Criteria(case=self.case, expected=Facts(governance_safe=False))
        with self.assertRaises(ValidationError):
            Criteria(case=self.case, expected=Facts(document_evidence=(
                self.page.model_copy(update={"origin": "model_extracted"}),)))

    def test_execution_failure(self):
        obs = Observation(case=self.case, run_id=self.run, invocation_id=self.invocation,
                          mode="synthetic", execution="failed")
        report = evaluate(self.criteria, obs)
        self.assertEqual(report.result.outcome, "FAIL")
        self.assertEqual(report.findings[0].reason, "technical_failure")
        self.assertTrue(all(f.reason == "unevaluated" for f in report.findings[1:]))

    def test_not_run(self):
        data = dict(case=self.case, run_id=self.run, mode="synthetic", execution="not_run")
        with self.assertRaises(ValidationError):
            Observation(**data)
        blocked = Observation(**data, blocker="missing_prerequisite")
        report = evaluate(self.criteria, blocked)
        self.assertEqual(report.result.outcome, "NOT_RUN")
        self.assertEqual(report.result.blocker, "missing_prerequisite")
        self.assertTrue(all(f.reason == "unevaluated" for f in report.findings))
        self.assertEqual(summarize((report,))["NOT_RUN"], 1)

    def test_correlation(self):
        result = self.score().result
        self.assertIsInstance(result, EvaluationResult)
        self.assertEqual((result.case_id, result.run_id, result.invocation_id),
                         (self.case.case_id, self.run, self.invocation))
        other = self.case.model_copy(update={"case_id": uuid4()})
        with self.assertRaises(ValueError):
            evaluate(self.criteria, self.observed().model_copy(update={"case": other}))

    def test_aggregate_isolation(self):
        report = self.score()
        self.assertEqual(summarize((report,)), dict(PASS=1, PARTIAL=0, FAIL=0, NOT_RUN=0))
        with self.assertRaises(ValueError):
            summarize((report, report))
        self.run = uuid4()
        with self.assertRaises(ValueError):
            summarize((report, self.score()))

    def test_feedback_is_not_a_baseline(self):
        candidate = HumanFeedback(investigation_id=uuid4(), investigation_version=1,
                                  evidence_version=1, decision_id=uuid4(), reviewer_id="example",
                                  timestamp=datetime.now(UTC), evidence=(self.row,), comment="revise")
        with self.assertRaises(TypeError):
            evaluate(candidate, self.observed())
        with self.assertRaises(ValidationError):
            Criteria(case=self.case, expected=candidate)

    def test_operational_isolation(self):
        for model in (AgentTask, InvestigationState, TraceEvent, EvaluationCase):
            self.assertNotIn("expected", model.model_fields)
            self.assertEqual(model.model_config["extra"], "forbid")
        with self.assertRaises(ValidationError):
            EvaluationCase(**self.case.model_dump(), expected=self.values)
        with self.assertRaises(ValidationError):
            AgentTask(investigation_id=uuid4(), investigation_version=1, agent_id="A02",
                      objective="fixture", claim_id=self.case.claim_id, expected=self.values)
        payload = self.score(business_outcome="different_result").model_dump_json()
        for value in ("fixture_disposition", "different_result", self.page.excerpt, self.case.claim_id):
            self.assertNotIn(value, payload)

    def test_registration_metadata_only(self):
        path = Path(__file__).resolve().parents[2] / "evaluation/golden_set_v1.json"
        meta = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(meta["baseline_scenarios"], 10)
        self.assertEqual(meta["registration"], "aggregate_metadata_only")
        self.assertNotIn("cases", meta)
        self.assertNotIn("answers", meta)
