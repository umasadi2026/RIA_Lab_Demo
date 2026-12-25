"""WP04D tests use only synthetic references and temporary SQLite files."""
import sqlite3
import subprocess
import unittest
from contextlib import closing
from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

from pydantic import ValidationError

from backend import investigations as inv, reviews as rv, traceability as tr
from backend.contracts import EvidenceReference, HumanFeedback, HumanReviewDecision, InvestigationState
from backend.tools.rules import Rule, RuleResult
from backend.tools.validation import Recovery


class ReviewTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(patch.object(inv, "_RUNTIME", root))
        self.path = root / "investigations.db"
        self.rules = self.enterContext(patch.object(rv, "get_payer_rules", return_value=RuleResult(
            "ok", tuple(Rule(f"BR{i:02}", "test", "fixture", "fixture", "1.0")
                        for i in range(1, 10)))))
        self.validate = self.enterContext(patch.object(
            rv, "validate_recovery_option", return_value=Recovery("supported", "fixture")))
        inv.initialize()
        tr.initialize()
        rv.initialize()
        self.ref = EvidenceReference(kind="row", source_version="1.0", table="claims",
                                     source_id="CLM-883")
        self.state = InvestigationState(claim_id="CLM-883", investigation_version=1,
                                        evidence_version=3, recommendation_version=2,
                                        status="blocked", evidence_status="complete",
                                        evidence=(self.ref,), review_status="approval_pending")
        self.meta = inv.create_investigation(self.state)
        self.key = self.meta.investigation_id
        self.now = datetime(2026, 1, 1, 10, tzinfo=timezone(timedelta(hours=2)))

    def request(self, version=1, **updates):
        args = dict(expected_version=version, review_type="recovery_approval",
                    proposed_action="mock_corrected_claim")
        return rv.create_request(self.key, **{**args, **updates})

    def decision(self, req, **updates):
        args = dict(investigation_id=self.key, investigation_version=req.investigation_version,
                    evidence_version=req.evidence_version, recommendation_version=req.recommendation_version,
                    request_id=req.request_id, review_type=req.review_type, reviewer_id="demo-1",
                    timestamp=self.now, reason="Checked fixture evidence", decision="approve",
                    evidence=(self.ref,))
        return HumanReviewDecision(**{**args, **updates})

    def save(self, req, **changes):
        return rv.record_decision(self.decision(req, **changes), reviewer_role="analyst")

    def feedback(self, decision, **updates):
        args = dict(investigation_id=self.key, investigation_version=1, evidence_version=3,
                    recommendation_version=2, decision_id=decision.decision_id, reviewer_id="demo-2",
                    timestamp=self.now, comment="Recheck source", evidence=(self.ref,))
        return HumanFeedback(**{**args, **updates})

    def submit(self, value):
        return rv.record_feedback(value, feedback_type="disagreement",
                                  reviewer_role="lead", reason="Source discrepancy")

    def advance(self, **updates):
        new = self.state.model_copy(update={"investigation_version": 2, **updates})
        return inv.save_state(self.key, new, expected_version=1)

    def test_decision_persistence_and_binding(self):
        req = self.request()
        saved = self.save(req)
        inv.initialize()
        rv.initialize()
        self.assertEqual(rv.get_request(req.request_id), req)
        self.assertEqual(rv.get_decision(saved.decision.decision_id), saved)
        self.assertEqual((req.evidence_version, req.recommendation_version), (3, 2))
        self.assertEqual(saved.decision.timestamp.hour, 8)
        self.assertEqual(saved.decision.timestamp.tzinfo, UTC)
        self.assertEqual(req.claim_id, self.state.claim_id)
        self.assertEqual(req.run_id, self.meta.run_id)
        self.assertEqual(req.rule_refs[-1].source_id, "BR09")
        self.assertEqual(saved.reviewer_role, "analyst")
        self.assertTrue(rv.is_current(saved.decision.decision_id))
        self.assertEqual(inv.get_state(self.key), self.state)
        self.validate.assert_called_once_with("CLM-883", "mock_corrected_claim", ())

    def test_stale_decision_and_history(self):
        first = self.save(self.request())
        old = first.decision.decision_id
        self.advance(evidence_version=4)
        self.assertFalse(rv.is_current(old))
        second = self.request(2)
        with self.assertRaises(rv.ReviewError):
            self.save(second, decision="reject")
        replacement = self.save(second, decision="reject", supersedes_id=old)
        self.assertEqual(rv.history(self.key), (first, replacement))
        self.assertTrue(rv.is_current(replacement.decision.decision_id))
        self.assertEqual(rv.get_decision(old), first)

    def test_stale_recommendation(self):
        req = self.request()
        self.advance(recommendation_version=3)
        with self.assertRaises(rv.StaleReview):
            self.save(req)
        with self.assertRaises(rv.StaleReview):
            self.request()
        self.assertEqual(rv.history(self.key), ())

    def test_new_request_invalidates_old(self):
        old = self.request()
        self.request()
        with self.assertRaises(rv.StaleReview):
            self.save(old)

    def test_rule_version_change(self):
        saved = self.save(self.request())
        original = self.rules.return_value.rules
        self.rules.return_value = RuleResult("ok", tuple(
            replace(rule, version="1.1") if rule.id == "BR07" else rule for rule in original
        ))
        self.assertFalse(rv.is_current(saved.decision.decision_id))
        self.assertEqual(rv.get_decision(saved.decision.decision_id), saved)

    def test_foreign_trace(self):
        other = inv.create_investigation(InvestigationState(
            claim_id="CLM-884", investigation_version=1, evidence_version=1,
            evidence_status="missing", status="pending"))
        event = tr.Record(investigation_id=other.investigation_id, run_id=other.run_id,
                          agent_id="A03", kind="runtime", invocation_id=uuid4(), task_id=uuid4(),
                          attempt_id=uuid4(), timestamp=self.now, status="running")
        tr.append(event)
        with self.assertRaises(rv.ReviewError):
            self.request(trace_event_id=event.event_id)

    def test_conflict_clarification(self):
        refs = tuple(EvidenceReference(kind="row", table="authorizations", source_id=identifier,
                                       source_version="1.0") for identifier in ("AR-881", "AR-882"))
        state = self.advance(evidence=refs, evidence_version=4, evidence_status="conflicting",
                             conflicts=("Conflicting fixture statuses",), gaps=("Check status",),
                             review_status="clarification_pending")
        with self.assertRaises(rv.ReviewError):
            self.save(self.request(2), evidence=refs)
        req = self.request(2, review_type="evidence_clarification", proposed_action=None)
        with self.assertRaises(ValidationError):
            self.decision(req)
        with self.assertRaises(ValidationError):
            self.decision(req, decision="clarify", evidence=())
        self.save(req, decision="clarify", evidence=refs)
        self.assertEqual(inv.get_state(self.key), state)
        self.assertEqual(rv.history(self.key)[0].decision.evidence, refs)
        self.validate.assert_not_called()

    def test_request_evidence_without_facts(self):
        state = self.advance(evidence=(), evidence_status="missing", gaps=("No source",),
                             recommendation_version=None, review_status="clarification_pending")
        req = self.request(2, review_type="evidence_clarification", proposed_action=None)
        saved = self.save(req, decision="request_evidence", evidence=())
        self.assertIsNone(saved.decision.recommendation_version)
        self.assertEqual(inv.get_state(self.key), state)

    def test_rejection_and_escalation(self):
        denied = self.save(self.request(), decision="reject")
        self.save(self.request(), decision="escalate", supersedes_id=denied.decision.decision_id)
        self.assertFalse(rv.is_current(denied.decision.decision_id))
        self.validate.assert_not_called()

    def test_no_override(self):
        req = self.request()
        for status in ("unsupported", "clarification_required"):
            self.validate.return_value = Recovery(status, "fixture")
            with self.assertRaises(rv.ReviewError):
                self.save(req)
        self.assertEqual(rv.history(self.key), ())

    def test_invalid_target_and_missing(self):
        with self.assertRaises(inv.NotFound):
            rv.create_request(uuid4(), expected_version=1, review_type="evidence_clarification")
        with self.assertRaises(ValidationError):
            self.request(proposed_action="submit")
        with self.assertRaises(rv.ReviewError):
            self.request(review_type="evidence_clarification")
        req = self.request()
        with self.assertRaises(inv.NotFound):
            self.save(req, request_id=uuid4())
        for change in (dict(evidence_version=9), dict(recommendation_version=8),
                       dict(investigation_version=2), dict(investigation_id=uuid4()),
                       dict(review_type="evidence_clarification", decision="clarify")):
            with self.assertRaises(rv.ReviewError):
                self.save(req, **change)

    def test_invalid_inputs(self):
        req = self.request()
        decision = self.decision(req)
        for changes in (dict(reason="  "), dict(evidence=()), dict(reviewer_id="")):
            with self.assertRaises(ValidationError):
                rv.record_decision(decision.model_copy(update=changes), reviewer_role="analyst")
        with self.assertRaises(ValidationError):
            rv.record_decision(decision, reviewer_role="")
        with self.assertRaises(rv.ReviewError):
            self.save(req, evidence=(self.ref.model_copy(update={"source_id": "CLM-884"}),))
        self.assertFalse(rv.history(self.key))

    def test_duplicate_and_cross_case(self):
        req = self.request()
        first = self.save(req)
        with self.assertRaises(rv.ReviewError):
            self.save(req, supersedes_id=first.decision.decision_id)
        other = self.state.model_copy(update={"claim_id": "CLM-884", "investigation_id": uuid4(),
                                             "evidence": (self.ref.model_copy(update={"source_id": "CLM-884"}),)})
        inv.create_investigation(other)
        target = rv.create_request(other.investigation_id, expected_version=1,
                                   review_type="recovery_approval", proposed_action="mock_corrected_claim")
        with self.assertRaises(rv.ReviewError):
            self.save(target)
        with self.assertRaises(rv.ReviewError):
            self.save(target, investigation_id=other.investigation_id, evidence=other.evidence,
                      decision_id=first.decision.decision_id, decision="reject")
        self.assertFalse(rv.history(other.investigation_id))

    def test_trace_binding(self):
        start = tr.Record(investigation_id=self.key, run_id=self.meta.run_id, agent_id="A03",
                          kind="runtime", invocation_id=uuid4(), task_id=uuid4(), attempt_id=uuid4(),
                          timestamp=self.now, status="running")
        tr.append(start)
        req = self.request(trace_event_id=start.event_id)
        self.assertEqual(self.save(req).request.trace_event_id, start.event_id)
        with self.assertRaises(rv.ReviewError):
            self.request(trace_event_id=uuid4())
        self.assertEqual(tr.timeline(self.key, self.meta.run_id), (start,))

    def test_feedback_candidate_isolation(self):
        saved = self.save(self.request())
        feedback = self.feedback(saved.decision)
        item = self.submit(feedback)
        self.assertEqual(item.feedback.status, "candidate")
        self.assertEqual(item.feedback.comment, "Recheck source")
        self.assertEqual(item.reason, "Source discrepancy")
        with self.assertRaises(rv.ReviewError):
            self.submit(feedback)
        self.assertEqual(inv.get_state(self.key), self.state)
        self.assertEqual(rv.history(self.key), (saved,))
        self.advance(evidence_version=4)
        rv.initialize()
        self.assertEqual(rv.feedback_history(feedback.decision_id), (item,))
        self.assertFalse(rv.is_current(feedback.decision_id))

    def test_feedback_validation(self):
        saved = self.save(self.request())
        value = self.feedback(saved.decision)
        with self.assertRaises(ValidationError):
            self.submit(value.model_copy(update={"status": "promoted"}))
        with self.assertRaises(ValidationError):
            rv.record_feedback(value, feedback_type="correction", reviewer_role="demo", reason=" ")
        for changes in (dict(investigation_id=uuid4()), dict(evidence_version=99)):
            with self.assertRaises(rv.ReviewError):
                self.submit(value.model_copy(update=changes))
        with self.assertRaises(inv.NotFound):
            self.submit(value.model_copy(update={"decision_id": uuid4()}))
        self.assertFalse(rv.feedback_history(value.decision_id))

    def test_append_only(self):
        saved = self.save(self.request())
        self.submit(self.feedback(saved.decision))
        with closing(sqlite3.connect(self.path)) as db:
            for table in ("review_requests", "review_decisions", "feedback_candidates"):
                for sql in (f"UPDATE {table} SET payload='x'", f"DELETE FROM {table}"):
                    with self.assertRaises(sqlite3.IntegrityError):
                        db.execute(sql)
        self.assertEqual(rv.history(self.key), (saved,))

    def test_rollback(self):
        first = self.save(self.request())
        feedback = self.submit(self.feedback(first.decision))
        req = self.request()
        with closing(sqlite3.connect(self.path)) as db:
            for table in ("review_decisions", "feedback_candidates"):
                db.execute(f"""CREATE TRIGGER fail_{table} AFTER INSERT ON {table}
                            BEGIN SELECT RAISE(ABORT, 'fixture'); END""")
        with self.assertRaises(inv.StorageError):
            self.save(req, decision="reject", supersedes_id=first.decision.decision_id)
        with self.assertRaises(inv.StorageError):
            self.submit(self.feedback(first.decision))
        self.assertEqual(rv.history(self.key), (first,))
        self.assertEqual(rv.feedback_history(first.decision.decision_id), (feedback,))

    def test_runtime_exclusion(self):
        subprocess.run(["git", "check-ignore", "-q", "--", "runtime/investigations.db"],
                       cwd=Path(__file__).resolve().parents[2], check=True)
