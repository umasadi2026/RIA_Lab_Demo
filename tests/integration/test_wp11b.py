"""Synthetic WP11 recovery. Child exits deliberately bypass Python cleanup."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
from uuid import UUID, uuid4

from backend import investigations as states, orchestration as ops, reviews, workflow
from backend.agents import a04_openai as adapter, a05_runtime
from backend.tools import documents, mock_correction
from tests.integration.test_wp10c import decision


def child(root, mode):
    with states._evaluation_root.set(Path(root)):
        if mode.startswith("cut-"):
            step = mode[4:]
            append = ops._append

            def cut(db, key, name, phase, *args):
                append(db, key, name, phase, *args)
                if name == step and phase == "done":
                    os._exit(71)  # commit of this journal outcome must roll back

            with patch.object(ops, "_append", cut):
                if step in ("human", "mock"):
                    case = workflow.investigate("CLM-001")
                    d = decision(case, "approve")
                    workflow.review(d, reviewer_role="analyst", target=case["target"])
                    workflow.resume(d.investigation_id, d.investigation_version, d.decision_id)
                else:
                    workflow.investigate("CLM-001")
            raise AssertionError("fault not reached")
        if mode == "before-A05":
            with patch.object(a05_runtime.a05, "_assess_with_evidence", side_effect=lambda *a, **k: os._exit(72)):
                workflow.investigate("CLM-001")
            raise AssertionError("fault not reached")
        if mode == "pause":
            return workflow.investigate("CLM-001")
        meta, = states.list_investigations()
        iid = meta.investigation_id
        result = workflow.recover(iid)
        if mode == "lost-reply":
            d = result["decision"].decision
            prepare = mock_correction.prepare_mock_corrected_claim

            def lose(*args):
                prepare(*args)
                os._exit(73)

            with patch.object(mock_correction, "prepare_mock_corrected_claim", lose):
                workflow.resume(iid, meta.current_version, d.decision_id)
        return {k: v.model_dump_json() if hasattr(v, "model_dump_json") else v for k, v in result.items()}


class Recovery(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(states._evaluation_root.set(self.root))
        workflow.initialize()

    def restart(self, mode="inspect", code=0):
        script = ("import json,sys; from tests.integration.test_wp11b import child; "
                  "print(json.dumps(child(*sys.argv[1:])))")
        run = subprocess.run([sys.executable, "-B", "-c", script, str(self.root), mode],
                             capture_output=True, timeout=45)
        self.assertEqual(run.returncode, code, run.stderr.decode(errors="replace"))
        if not code:
            data = json.loads(run.stdout)
            with (self.root / "observations.jsonl").open("a", encoding="utf8") as log:
                print(json.dumps([mode, data]), file=log)
            return data

    def count(self):
        with states._transaction() as db:
            return db.execute("SELECT count(*) FROM workflow_events WHERE step='mock' AND phase='done'").fetchone()[0]

    def record(self, case, choice="approve"):
        d = decision(case, choice)
        workflow.review(d, reviewer_role="analyst", target=case.get("target"))
        return d.investigation_id, d.investigation_version, d.decision_id

    def test_exact_restart_and_lost_reply(self):
        case = self.restart("pause")
        iid = UUID(case["investigation_id"])
        with states._transaction() as db:
            original = [db.execute(q).fetchone()[0] for q in (
                "SELECT payload FROM workflow_events WHERE step='A02' AND phase='done'",
                "SELECT payload FROM a03_results", "SELECT payload FROM a05_results")]
        saved = self.restart()
        self.assertEqual(saved["status"], "awaiting_review")
        self.assertEqual(saved["state"], states.get_state(iid).model_dump_json())
        self.assertEqual(saved["claim"], json.loads(original[0]))
        self.assertEqual(saved["authorization"].encode(), bytes_of(original[1]))
        self.assertEqual(saved["assessment"].encode(), bytes_of(original[2]))
        args = self.record(case)
        self.assertEqual(self.restart()["status"], "decision_recorded")
        self.restart("lost-reply", 73)
        completed = self.restart()
        self.assertEqual(completed["status"], "simulated_only")
        self.assertEqual(completed["outcome"]["target"], case["target"])
        with self.assertRaises(ops.Hold):
            workflow.resume(*args)
        self.assertEqual(self.count(), 1)
        self.assertEqual(workflow.investigate("CLM-001")["status"], "inspection_only")

    def interruption(self, step, code=71):
        self.restart("cut-"+step if code == 71 else "before-A05", code)
        result = self.restart()
        self.assertEqual(result["status"], "held")
        self.assertIn(step, result["reason"])
        meta, = states.list_investigations()
        iid = meta.investigation_id
        self.assertEqual(workflow.investigate(meta.claim_id)["investigation_id"], str(iid))
        records = reviews.history(iid)
        self.assertEqual(len(records), int(step in ("human","mock")))
        did = records[0].decision.decision_id if records else uuid4()
        with self.assertRaises(ops.Hold):
            workflow.resume(iid, meta.current_version, did)
        self.assertEqual(self.count(), 0)
        with states._transaction() as db:
            self.assertEqual(db.execute("SELECT phase FROM workflow_events WHERE step=?", (step,)).fetchall(),
                             [("start",)])
            self.assertEqual(db.execute("SELECT count(*) FROM a05_results").fetchone()[0],
                             int(code == 71 and step not in ("A02","A03")))
            self.assertEqual(db.execute("pragma integrity_check").fetchall(), [("ok",)])
            self.assertFalse(db.execute("pragma foreign_key_check").fetchall())

    def test_claim_commit(self):
        self.interruption("A02")

    def test_authorization_commit(self):
        self.interruption("A03")

    def test_before_assessment(self):
        self.interruption("A05", 72)

    def test_after_assessment(self):
        self.interruption("A05")

    def test_request_rollback(self):
        self.interruption("review")
        with states._transaction() as db:
            self.assertFalse(db.execute("SELECT * FROM review_requests").fetchall())

    def test_decision_commit(self):
        self.interruption("human")

    def test_simulation_rollback(self):
        self.interruption("mock")

    def test_missing_terminal(self):
        args = self.record(workflow.investigate("CLM-001"))
        read = a05_runtime._events
        with patch.object(a05_runtime, "_events", side_effect=lambda *a: read(*a)[:-1]):
            with self.assertRaises(ops.MissingTerminalTrace):
                workflow.resume(*args)
        self.assertIn("MissingTerminalTrace", self.restart()["reason"])
        with self.assertRaises(ops.Hold):
            workflow.resume(*args)
        self.assertEqual(self.count(), 0)

    def test_wrong_role_and_supersession(self):
        case = workflow.investigate("CLM-001")
        with self.assertRaises(ops.Hold):
            workflow.review(decision(case, "approve"), reviewer_role="observer", target=case["target"])
        iid, v, did = self.record(case)
        newer = reviews.create_request(iid, expected_version=v, review_type="recovery_approval",
                                       proposed_action="mock_corrected_claim")
        rejection = decision(case, "reject").model_copy(update={"supersedes_id": did,
                                                                  "request_id": newer.request_id})
        reviews.record_decision(rejection, reviewer_role="analyst")
        self.assertEqual(self.restart()["status"], "held")
        with self.assertRaises(ops.Hold):
            workflow.resume(iid, v, did)
        self.assertEqual(self.count(), 0)

    def test_missing_supervisor_input(self):
        args = self.record(workflow.investigate("CLM-001"))
        meta = states.get_investigation(args[0])
        start = workflow.traceability.timeline(args[0], meta.run_id)[0]
        source = self.root / str(start.attempt_id) / start.input_ref
        source.rename(source.with_suffix(".withheld"))
        self.assertIn("missing supervisor artifact", self.restart()["reason"])
        with self.assertRaises(ops.Hold):
            workflow.resume(*args)
        self.assertEqual(self.count(), 0)

    def test_rejected(self):
        args = self.record(workflow.investigate("CLM-003"), "reject")
        workflow.resume(*args)
        self.assertEqual(self.restart()["status"], "rejected")
        self.assertEqual(self.count(), 0)

    def test_clarification(self):
        args = self.record(workflow.investigate("CLM-002"), "request_evidence")
        workflow.resume(*args)
        self.assertEqual(self.restart()["status"], "clarification_held")
        self.assertEqual(self.count(), 0)

    def test_distinct_work_after_cancel(self):
        meta = ops.intake("CLM-001")
        original = states.get_state(meta.investigation_id)
        states.save_state(meta.investigation_id, original.model_copy(update=dict(
            investigation_version=2, status="cancelled")), expected_version=1)
        fresh = ops.intake("CLM-001")
        self.assertNotEqual(meta.investigation_id, fresh.investigation_id)
        self.assertEqual(states.get_state(meta.investigation_id, 1), original)

    def test_tool_down(self):
        with patch.object(ops.a02_runtime, "run_a02", side_effect=OSError("offline")) as call:
            with self.assertRaises(OSError):
                workflow.investigate("CLM-001")
            self.assertEqual(call.call_count, 1)
        self.assertIn("OSError", self.restart()["reason"])
        self.assertEqual(workflow.investigate("CLM-001")["status"], "inspection_only")

    def test_pdf_timeout(self):
        with patch.object(documents.subprocess, "run", side_effect=subprocess.TimeoutExpired("reader", 15)) as call:
            self.assertEqual(documents.extract_pdf_text("DOC-001").error, "reader_timeout")
            self.assertEqual(call.call_count, 1)

    def test_offline_transport(self):
        # Adapter faults only. No extraction, real document, provider, reservation or credential.
        for error, expected in [(TimeoutError(), "timeout"), (OSError(), "connection_failure"),
                                (None, "invalid_envelope"), (None, "insufficient_budget")]:
            observer = Mock()
            req = Mock(document_id="DOC-001", invocation_id=uuid4(), request_id=uuid4(),
                       payload='{"instructions":"","untrusted_document":{}}', model=adapter.MODEL)
            observer.prepared.task.claim_id = "CLM-002"
            observer.prepared.task.invocation_id = req.invocation_id
            observer.prepared.documents = (None,)
            observer.prepared.context.return_value = (None,)
            send = Mock(side_effect=[(200, b'{"object":"response.input_tokens","input_tokens":10}'),
                                     error or (200, b"{")])
            client = adapter.OpenAIPilot(mock_http=send, dummy_key="offline-only",
                                         remaining_nanos=0 if expected == "insufficient_budget" else adapter.CEILING)
            with adapter._observer.set(observer), patch.object(adapter, "_reserve", return_value=True), \
                    patch.object(client, "request", return_value=req):
                self.assertEqual(client.dispatch(req), (None, expected))
                self.assertEqual(send.call_count, 0 if expected == "insufficient_budget" else 2)
                if send.called:
                    self.assertEqual(client.attempts[0].error, expected)
                    self.assertEqual(client.dispatch(req)[1], "invalid_configuration")
                    self.assertEqual(send.call_count, 2)


def bytes_of(value):
    return value if isinstance(value, bytes) else value.encode()
