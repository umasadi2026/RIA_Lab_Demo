"""Connected synthetic controls. Review decisions here are explicit test inputs only."""
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from datetime import UTC, datetime
from pathlib import Path
import json
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from uuid import UUID, uuid4

from backend import investigations as db, orchestration as ops, reviews, traceability, workflow
from backend.contracts.review import HumanReviewDecision
from backend.tools.claims import get_claim


def decision(outcome, choice):
    req = reviews.get_request(UUID(outcome["request_id"]))
    state = db.get_state(req.investigation_id)
    return HumanReviewDecision(request_id=req.request_id, investigation_id=req.investigation_id,
        investigation_version=req.investigation_version, evidence_version=req.evidence_version,
        recommendation_version=req.recommendation_version, reviewer_id="synthetic-reviewer",
        timestamp=datetime.now(UTC), review_type=req.review_type, decision=choice,
        reason="Offline scripted human input for workflow validation", evidence=state.evidence)


class Connected(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(db._evaluation_root.set(self.root))
        workflow.initialize()

    def steps(self, iid):
        with db._transaction() as store:
            return ops._journal(store, str(iid))[1]

    def record(self, case, choice):
        d = decision(case, choice)
        workflow.review(d, reviewer_role="analyst", target=case.get("target"))
        self.assertNotIn("mock", self.steps(d.investigation_id))
        return d.investigation_id, d.investigation_version, d.decision_id

    def test_pause_approval_restart(self):
        original = get_claim("CLM-001")
        case = workflow.investigate("CLM-001")
        self.assertEqual(case["status"], "await_approval")
        args = self.record(case, "approve")
        script = """
import sys, json
from pathlib import Path
from uuid import UUID
from backend import investigations as db, workflow
with db._evaluation_root.set(Path(sys.argv[1])):
    print(json.dumps(workflow.resume(UUID(sys.argv[2]),int(sys.argv[3]),UUID(sys.argv[4]))))
"""
        output = subprocess.check_output([sys.executable, "-B", "-c", script, str(self.root), *map(str,args)])
        self.assertEqual(json.loads(output)["status"], "simulated_only")
        self.assertEqual(get_claim("CLM-001"), original)
        self.assertEqual(self.steps(args[0])["mock"][1]["simulated"]["authorization_reference"],
                         case["change"]["proposed_value"])
        with self.assertRaises(ops.Hold):
            workflow.resume(*args)

    def test_rejected(self):
        args = self.record(workflow.investigate("CLM-003"), "reject")
        self.assertEqual(workflow.resume(*args)["status"], "rejected")
        with self.assertRaises(ops.Hold):
            workflow.resume(*args)
        self.assertNotIn("mock", self.steps(args[0]))

    def test_concurrent_resume(self):
        args = self.record(workflow.investigate("CLM-004"), "approve")
        def resume():
            try:
                return workflow.resume(*args)["status"]
            except ops.Hold:
                return "withheld"
        with ThreadPoolExecutor(2) as pool:
            jobs = [pool.submit(copy_context().run, resume) for _ in range(2)]
            self.assertCountEqual([j.result() for j in jobs], ["simulated_only", "withheld"])

    def test_duplicate_start(self):
        with ThreadPoolExecutor(2) as pool:
            jobs = [pool.submit(copy_context().run, workflow.investigate, "CLM-001") for _ in range(2)]
            cases = [j.result() for j in jobs]
        self.assertCountEqual([c["status"] for c in cases], ["await_approval", "inspection_only"])
        self.assertEqual(cases[0]["investigation_id"], cases[1]["investigation_id"])
        meta, = db.list_investigations()
        history = db.get_history(meta.investigation_id)
        self.assertEqual(workflow.investigate(meta.claim_id)["status"], "inspection_only")
        self.assertEqual(db.get_history(meta.investigation_id), history)

    def test_paid(self):
        for claim in ("CLM-009", "CLM-010"):
            self.assertEqual(workflow.investigate(claim), {"status":"suppressed"})
        self.assertFalse(db.list_investigations())

    def test_conflict_clarification(self):
        case = workflow.investigate("CLM-008")
        self.assertEqual(case["status"], "clarify")
        args = self.record(case, "clarify")
        self.assertEqual(workflow.resume(*args)["status"], "clarification_held")
        self.assertTrue(db.get_state(args[0]).conflicts)
        self.assertNotIn("A05", self.steps(args[0]))

    def test_document_holds(self):
        with patch.object(workflow.a04_runtime, "run_a04", side_effect=AssertionError), \
                patch.object(workflow.a04_runtime, "revalidate_a03", side_effect=AssertionError):
            for claim in ("CLM-002", "CLM-005", "CLM-006", "CLM-007"):
                case = workflow.investigate(claim)
                self.assertEqual(case["status"], "verify_document")
                args = self.record(case, "request_evidence")
                self.assertEqual(workflow.resume(*args)["status"], "clarification_held")
                self.assertFalse({"A05","mock","reassessment"} & self.steps(args[0]).keys())

    def test_foreign_decision(self):
        a = self.record(workflow.investigate("CLM-001"), "approve")
        b = self.record(workflow.investigate("CLM-003"), "approve")
        with self.assertRaises(ops.Hold):
            workflow.resume(a[0], a[1], b[2])
        self.assertNotIn("mock", self.steps(a[0]))

    def test_no_approval(self):
        case = workflow.investigate("CLM-001")
        with self.assertRaises(ops.Hold):
            workflow.resume(UUID(case["investigation_id"]), case["version"], uuid4())
        with self.assertRaises(ops.Hold):
            workflow.review(decision(case, "approve"), reviewer_role="analyst", target="0"*64)
        self.assertFalse(reviews.history(UUID(case["investigation_id"])))

    def test_stale_evidence(self):
        iid, v, did = self.record(workflow.investigate("CLM-001"), "approve")
        state = db.get_state(iid)
        db.save_state(iid, state.model_copy(update=dict(investigation_version=v+1,
            evidence_version=state.evidence_version+1)), expected_version=v)
        with self.assertRaises(ops.Hold):
            workflow.resume(iid, v, did)
        self.assertNotIn("mock", self.steps(iid))

    def test_refuse_repeated_proposal(self):
        with patch.object(ops, "check_proposal", side_effect=ops.Hold("damaged")):
            with self.assertRaises(ops.Hold):
                workflow.investigate("CLM-001")
        meta, = db.list_investigations()
        self.assertEqual(workflow.investigate(meta.claim_id)["status"], "inspection_only")
        self.assertFalse(db.get_state(meta.investigation_id).task_ids)

    def test_active_limit(self):
        with patch.object(ops, "LIMIT_NS", 1), self.assertRaises(ops.Hold):
            workflow.investigate("CLM-001")
        meta, = db.list_investigations()
        self.assertFalse(db.get_state(meta.investigation_id).task_ids)

    def test_trace_complete(self):
        case = workflow.investigate("CLM-001")
        meta, = db.list_investigations()
        events = traceability.timeline(meta.investigation_id, meta.run_id)
        self.assertEqual([e.agent_id for e in events if e.kind=="agent" and e.status=="succeeded"],
                         ["A01","A02","A01","A03","A01","A05"])
        self.assertCountEqual([e.attempt_id for e in events if e.status=="running"],
                              [e.attempt_id for e in events if e.status!="running"])
        self.assertEqual(str(events[-1].output_ref),case["result_id"])

    def test_no_history_substitution(self):
        workflow.investigate("CLM-002")
        with self.assertRaises(ops.Hold):
            workflow.inspect_history()

    def test_no_actual_store(self):
        with db._evaluation_root.set(None):
            for action in (workflow.initialize, workflow.inspect_history,
                           lambda: workflow.investigate("CLM-001")):
                with self.assertRaises(ops.Hold):
                    action()
