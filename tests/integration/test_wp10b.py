"""One isolated operation at a time. Frozen public A05 outputs, no graph or model."""
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from dataclasses import replace
from datetime import UTC, datetime
import json
from pathlib import Path
import shutil
import tempfile
from threading import Barrier
import unittest
from unittest.mock import patch
from uuid import UUID, uuid4

from backend import investigations as states, orchestration as flow, reviews, traceability
from backend.agents import a05_runtime
from backend.contracts.review import HumanReviewDecision
from backend.tools import mock_correction as mock
from backend.tools.claims import get_claim


class Isolated(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.addCleanup(states._evaluation_root.reset, states._evaluation_root.set(self.root))

    def fresh(self):
        states.initialize()
        traceability.initialize()
        reviews.initialize()
        flow.initialize()
        return flow.intake("CLM-001").investigation_id

    def fixture(self, slot="h01"):
        folder = Path(__file__).resolve().parents[2] / "runtime/wp08_d4a_v2/stores" / slot
        for file in folder.iterdir():
            shutil.copyfile(file, self.root / file.name)
        flow.initialize()
        with states._transaction() as db:
            row, = db.execute("SELECT investigation_id,result_id,saved_version FROM a05_results")
        self.iid, self.rid = UUID(row[0]), UUID(row[1])
        self.v = states.get_investigation(self.iid).current_version

    def request(self):
        self.req, self.change, self.pin = mock.request_correction(self.iid, self.v, self.rid)
        state = states.get_state(self.iid)
        self.d = HumanReviewDecision(request_id=self.req.request_id, investigation_id=self.iid,
            investigation_version=self.v, evidence_version=state.evidence_version,
            recommendation_version=state.recommendation_version, reviewer_id="synthetic-reviewer",
            timestamp=datetime.now(UTC), review_type="recovery_approval", decision="approve",
            reason="Synthetic approval test", evidence=state.evidence)

    def reviewed(self, answer="approve"):
        self.fixture()
        self.request()
        self.d = self.d.model_copy(update={"decision": answer})
        mock.record_review(self.d, self.pin, reviewer_role="analyst")

    def prepare(self):
        return mock.prepare_mock_corrected_claim(self.iid, self.v, self.d.decision_id)

    def count(self):
        with states._transaction() as db:
            return db.execute("SELECT count(*) FROM workflow_events WHERE step='mock' AND phase='done'").fetchone()[0]

    def test_approved_copy_only(self):
        self.reviewed()
        before = states.get_history(self.iid)
        original = get_claim("CLM-001").claim
        result = self.prepare()
        self.assertEqual(result.original, original)
        self.assertIsNone(original.authorization_reference)
        self.assertEqual(result.simulated, replace(original, authorization_reference=self.change.proposed_value))
        self.assertEqual(result.target, self.pin)
        self.assertEqual(states.get_history(self.iid), before)
        self.assertEqual(original, get_claim("CLM-001").claim)
        self.assertEqual(self.count(), 1)
        with self.assertRaises(flow.Hold):
            self.prepare()

    def test_duplicate_race(self):
        self.reviewed()
        def compete():
            try:
                self.prepare()
                return True
            except flow.Hold:
                return False
        with ThreadPoolExecutor(2) as pool:
            jobs = [pool.submit(copy_context().run, compete) for _ in range(2)]
            self.assertEqual(sum(j.result() for j in jobs), 1)
        self.assertEqual(self.count(), 1)

    def test_rejection(self):
        self.reviewed("reject")
        with self.assertRaises(flow.Hold):
            self.prepare()
        self.assertEqual(self.count(), 0)

    def test_stale_request(self):
        self.reviewed()
        reviews.create_request(self.iid, expected_version=self.v, review_type="recovery_approval",
                               proposed_action="mock_corrected_claim")
        with self.assertRaises(flow.Hold):
            self.prepare()

    def test_no_decision(self):
        self.fixture()
        self.request()
        with self.assertRaises(flow.Hold):
            self.prepare()

    def test_unbound_approval(self):
        self.fixture()
        self.request()
        reviews.record_decision(self.d, reviewer_role="analyst")
        with self.assertRaises(flow.Hold):
            self.prepare()

    def test_wrong_digest(self):
        self.fixture()
        self.request()
        with self.assertRaises(flow.Hold):
            mock.record_review(self.d, "0"*64, reviewer_role="analyst")
        self.assertFalse(reviews.history(self.iid))

    def test_foreign_result(self):
        self.fixture()
        with self.assertRaises(flow.Hold):
            mock.request_correction(self.iid, self.v, uuid4())
        with states._transaction() as db:
            self.assertFalse(db.execute("SELECT * FROM review_requests").fetchall())

    def test_missing_receipt(self):
        self.reviewed()
        next(self.root.glob("*-end.json")).write_bytes(b"{}")
        with self.assertRaises((a05_runtime.CaptureError, KeyError)):
            self.prepare()
        self.assertEqual(self.count(), 0)

    def test_atomic_request(self):
        self.fixture()
        real = flow._append
        def fault(db, key, step, phase, *args):
            if phase == "done":
                db.execute("SELECT * FROM nonexistent_fault_table")
            return real(db, key, step, phase, *args)
        with patch.object(flow, "_append", fault), self.assertRaises(states.StorageError):
            self.request()
        with states._transaction() as db:
            self.assertFalse(db.execute("SELECT * FROM review_requests").fetchall())

    def test_interrupted_review(self):
        self.fixture()
        self.request()
        with patch.object(flow, "_append", wraps=flow._append) as insert:
            real = insert._mock_wraps
            def fault(db, key, step, phase, *args):
                if phase == "done":
                    raise KeyboardInterrupt()
                return real(db, key, step, phase, *args)
            insert.side_effect = fault
            with self.assertRaises(KeyboardInterrupt):
                mock.record_review(self.d, self.pin, reviewer_role="analyst")
        self.assertTrue(reviews.history(self.iid))
        with self.assertRaises(flow.Hold):
            self.prepare()

    def test_initial_proposal(self):
        iid = self.fresh()
        self.assertEqual(flow.propose(iid, 1).target_agent, "A02")
        self.assertEqual(flow.check_proposal(iid, 1).objective, "assess_claim")
        with self.assertRaises(flow.Hold):
            flow.propose(iid, 1)
        self.assertFalse(states.get_state(iid).task_ids)

    def test_tampered_proposal(self):
        iid = self.fresh()
        flow.propose(iid, 1)
        event = traceability.timeline(iid, states.get_investigation(iid).run_id)[-1]
        path = self.root / str(event.attempt_id) / event.output_ref
        path.write_bytes(path.read_bytes().replace(b'"A02"', b'"A05"'))
        with self.assertRaises(ValueError):
            flow.check_proposal(iid, 1)

    def test_wrong_decision(self):
        self.reviewed()
        with self.assertRaises(states.NotFound):
            mock.prepare_mock_corrected_claim(self.iid, self.v, uuid4())
        self.assertEqual(self.count(), 0)

    def test_changed_reviewer_record(self):
        self.reviewed()
        with self.assertRaises(states.StorageError), states._transaction(write=True) as db:
            db.execute("UPDATE review_decisions SET reviewer_role='changed'")
        # Simulate damage beyond the ordinary write protections on this disposable copy.
        with states._transaction(write=True) as db:
            db.execute("DROP TRIGGER protect_review_decisions_UPDATE")
            db.execute("UPDATE review_decisions SET reviewer_role='changed'")
        reviews.initialize()
        with self.assertRaises(flow.Hold):
            self.prepare()
        self.assertEqual(self.count(), 0)

    def test_first_attempt_and_exact_handoff(self):
        iid = self.fresh()
        original = flow.capture_claim(iid, 1)
        self.assertEqual(flow.load_claim(iid, 2).model_dump_json(), original.model_dump_json())
        with self.assertRaises(flow.Hold):
            flow.capture_claim(iid, 2)
        with self.assertRaises(flow.Hold):
            flow.load_claim(iid, 1)

    def test_intake(self):
        iid = self.fresh()
        for claim in ("CLM-009", "CLM-010", "CLM-999", "invalid"):
            with self.assertRaises(flow.Hold):
                flow.intake(claim)
        self.assertEqual(flow.intake("CLM-001"), flow.InspectionOnly(iid))

    def test_duplicate_inspects_current_history(self):
        iid = self.fresh()
        states.save_state(iid, states.get_state(iid).model_copy(update=dict(
            investigation_version=2, status="blocked")), expected_version=1)
        before = states.get_history(iid)
        meta = states.get_investigation(iid)
        self.assertEqual(flow.intake("CLM-001"), flow.InspectionOnly(iid))
        self.assertEqual(states.get_history(iid), before)
        self.assertEqual(states.get_investigation(iid), meta)
        self.assertFalse(traceability.timeline(iid, meta.run_id))
        receipts = [json.loads(p.read_bytes()) for p in self.root.glob("*/end.json")]
        self.assertCountEqual([(r["status"], r["investigation"]) for r in receipts],
                              [("created", str(iid)), ("inspection_only", str(iid))])

    def test_concurrent_duplicate_returns_winner(self):
        self.fresh()  # unrelated active ID must never be returned
        ready = Barrier(2, timeout=10)
        def start():
            ready.wait()
            return flow.intake("CLM-003")
        with ThreadPoolExecutor(2) as pool:
            jobs = [pool.submit(copy_context().run, start) for _ in range(2)]
            results = [job.result() for job in jobs]
        winner, = [m for m in states.list_investigations() if m.claim_id == "CLM-003"]
        iid = winner.investigation_id
        self.assertCountEqual(results, [winner, flow.InspectionOnly(iid)])
        self.assertTrue(winner.active)
        initial, = states.get_history(iid)
        self.assertEqual(initial.status, "pending")
        self.assertFalse(initial.task_ids)
        self.assertFalse(traceability.timeline(iid, winner.run_id))
        receipts = [json.loads(p.read_bytes()) for p in self.root.glob("*/end.json")]
        self.assertCountEqual([r["status"] for r in receipts if r["investigation"] == str(iid)],
                              ["created", "inspection_only"])

    def test_decision_limit(self):
        iid = self.fresh()
        for n in range(1,9):
            with flow.operation(iid, n, f"decision/{n}") as (finish, _, _):
                with states._transaction(write=True) as db:
                    finish(db, {})
            states.save_state(iid, states.get_state(iid).model_copy(
                update=dict(investigation_version=n+1)), expected_version=n)
        with self.assertRaisesRegex(flow.Hold, "decision limit"):
            flow.propose(iid, 9)

    def test_time_exhausted_across_resume(self):
        iid = self.fresh()
        ticks = [0, 0, 0, 59_000_000_000, 0, 0, 0, 1_000_000_000, 1_000_000_000]
        with patch.object(flow, "monotonic_ns", side_effect=ticks):
            with flow.operation(iid, 1, "decision/1") as (finish, _, _):
                with states._transaction(write=True) as db:
                    finish(db, {})
            with self.assertRaisesRegex(flow.Hold, "active time exhausted"):
                with flow.operation(iid, 1, "A02") as (finish, _, ms):
                    self.assertEqual(ms, 1000)
                    with states._transaction(write=True) as db:
                        finish(db, {})
        with self.assertRaises(flow.Hold):
            flow.capture_claim(iid, 1)

    def test_each_step_once(self):
        iid = self.fresh()
        for step in flow.STEPS:
            with self.subTest(step=step):
                with flow.operation(iid, 1, step) as (finish, _, _):
                    with states._transaction(write=True) as db:
                        finish(db, {})
                with self.assertRaises(flow.Hold):
                    with flow.operation(iid, 1, step):
                        self.fail()
        with self.assertRaises(flow.Hold):
            with flow.operation(iid, 1, "A04"):
                self.fail()

    def test_resume_in_new_interpreter(self):
        import subprocess
        import sys
        self.reviewed()
        script = """
from pathlib import Path
import sys
from uuid import UUID
from backend import investigations as db
from backend.tools.mock_correction import prepare_mock_corrected_claim
with db._evaluation_root.set(Path(sys.argv[1])):
    copy = prepare_mock_corrected_claim(UUID(sys.argv[2]), int(sys.argv[3]), UUID(sys.argv[4]))
    assert copy.simulated.authorization_reference == 'AUTH-4601'
"""
        subprocess.run([sys.executable, "-B", "-c", script, str(self.root), str(self.iid),
                        str(self.v), str(self.d.decision_id)], check=True)
        self.assertEqual(self.count(), 1)
        with self.assertRaises(flow.Hold):
            self.prepare()

    def test_late_decision(self):
        self.reviewed()
        state = states.get_state(self.iid)
        states.save_state(self.iid, state.model_copy(update=dict(
            investigation_version=self.v + 1, evidence_version=state.evidence_version + 1)),
            expected_version=self.v)
        with self.assertRaises(flow.Hold):
            self.prepare()
        self.assertEqual(self.count(), 0)

    def test_mock_commit_fault(self):
        self.reviewed()
        real = flow._append
        def fault(db, key, step, phase, *args):
            real(db, key, step, phase, *args)
            if phase == "done":
                raise OSError("audit failure")
        with patch.object(flow, "_append", fault), self.assertRaises(states.StorageError) as error:
            self.prepare()
        self.assertIsInstance(error.exception.__cause__, OSError)
        self.assertEqual(self.count(), 0)
        with self.assertRaises(flow.Hold):
            self.prepare()

    def test_no_live_store(self):
        with states._evaluation_root.set(None):
            with self.assertRaises(flow.Hold):
                flow.initialize()

    def test_other_supported_claims(self):
        for slot, expected in (("h04", "AUTH-4603"), ("h05", "AUTH-4604")):
            with self.subTest(slot=slot):
                self.fixture(slot)
                self.request()
                mock.record_review(self.d, self.pin, reviewer_role="analyst")
                self.assertEqual(self.prepare().simulated.authorization_reference, expected)

    def test_all_non_supported_histories(self):
        for n in (2, 3, 6, 7, 8, 9, 10, 11):
            with self.subTest(n=n):
                self.fixture(f"h{n:02}")
                with self.assertRaises(a05_runtime.CaptureError):
                    self.request()
                with states._transaction() as db:
                    self.assertFalse(db.execute("SELECT * FROM review_requests").fetchall())
                self.assertEqual(self.count(), 0)

    def test_f20_fresh_process(self):
        import subprocess
        import sys
        from hashlib import sha256
        iid = self.fresh()
        raw = flow.capture_claim(iid, 1).model_dump_json().encode()
        script = """
from pathlib import Path
from hashlib import sha256
from uuid import UUID
from backend import investigations as db, orchestration
import sys
with db._evaluation_root.set(Path(sys.argv[1])):
    result = orchestration.load_claim(UUID(sys.argv[2]), 2)
    print(sha256(result.model_dump_json().encode()).hexdigest())
"""
        recovered = subprocess.check_output([sys.executable, "-B", "-c", script, str(self.root), str(iid)])
        self.assertEqual(recovered.decode().strip(), sha256(raw).hexdigest())

    def test_immutable_journal(self):
        iid = self.fresh()
        flow.capture_claim(iid, 1)
        for sql in ("DELETE FROM workflow_events", "UPDATE workflow_events SET payload='{}'",
                    "INSERT OR REPLACE INTO workflow_events SELECT * FROM workflow_events"):
            with self.assertRaises(states.StorageError), states._transaction(write=True) as db:
                db.execute(sql)
        self.assertEqual(flow.load_claim(iid, 2).claim_id, "CLM-001")
