"""Disposable durable stores. No operator invocation, credentials or external HTTP."""
import json
import os
import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from backend import evaluation_batch as batch, evaluation_budget as ledger
from backend.agents import a04_openai as api
from backend.contracts.a04 import DocumentInterpretation
from tests.integration.test_a04_openai import envelope


class Interrupted(BaseException):
    pass


class Durable(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "wp07f-mock-v1"
        self.calls = []
        self.enterContext(patch("socket.socket.connect", side_effect=AssertionError("network")))
        self.http = self.enterContext(patch.object(api.http.client, "HTTPSConnection",
                                                   side_effect=AssertionError("network")))
        self.addCleanup(self.http.assert_not_called)
        self.enterContext(patch.object(batch, "os", SimpleNamespace(fsync=os.fsync, path=os.path)))
        self.response = envelope()
        self.count = 2000
        self.fault = None

    def rows(self):
        with closing(sqlite3.connect((self.root / "reservations.db").as_uri() + "?mode=ro", uri=True)) as db:
            return db.execute("SELECT claim,phase,nanos FROM offline_wp07f ORDER BY claim").fetchall()

    def post(self, path, payload, correlation):
        req = json.loads(payload)
        doc = json.loads(req["input"])["document_id"]
        self.calls.append((path, doc, req, self.rows()[-1][1]))
        if path == api.COUNT:
            return 200, json.dumps(dict(object="response.input_tokens", input_tokens=self.count)).encode()
        if self.fault == "timeout":
            raise TimeoutError
        if self.fault == "broken":
            return 200, b"{"
        reply = DocumentInterpretation(document_id=doc, source_version="1.0", outcome="uncertain",
                                       gaps=("Simulated ambiguity",))
        self.response["id"] = "resp_same" if self.fault == "duplicate" else "resp_" + doc
        self.response["output"][0]["content"][0]["text"] = reply.model_dump_json()
        return 200, json.dumps(self.response).encode()

    def run_mock(self):
        self.receipt = batch.run_mock(self.temp, self.post)
        return batch.inspect(self.root, self.receipt)

    def test_reopen(self):
        result = self.run_mock()
        self.assertEqual([s["state"] for s in result["slots"].values()], ["review_pending"] * 3)
        self.assertEqual(result["rubric"], batch.base._RECEIPT)
        self.assertEqual(len(result["controls"]), 8)
        self.assertEqual(len(result["exclusions"]), 6)
        self.assertEqual(len(self.calls), 6)
        self.assertEqual(sum(row[2] for row in self.rows()), 105000000)
        for i, doc in enumerate(("DOC-002", "DOC-003", "DOC-004")):
            count, create = self.calls[2*i:2*i+2]
            self.assertEqual((count[0], count[1], count[3]), (api.COUNT, doc, "count_unknown"))
            self.assertEqual((create[0], create[1], create[3]), (api.CREATE, doc, "interpretation_unknown"))
            wire = create[2]
            self.assertEqual((wire["model"], wire["tools"], wire["max_output_tokens"],
                              wire["store"], wire["stream"]), ("gpt-6.1-terra", [], 4000, False, False))
            self.assertNotIn("previous_response_id", wire)
            self.assertEqual({k: wire[k] for k in count[2]}, count[2])
            original = json.loads((self.root / (doc + "-original.json")).read_bytes())
            data = original["data"]
            self.assertTrue(original["simulated"])
            run = data["execution"]
            self.assertEqual(run["result"]["verification_status"], "unverified")
            self.assertEqual(run["result"]["outcome"], "unresolved")
            self.assertEqual(run["attempts"][0]["provider_record"]["calculated_nanos"], 3775000)
            self.assertEqual([e["agent_id"] for e in data["trace"] if e["kind"] == "agent"
                              and e["status"] == "succeeded"], ["A02", "A03", "A04"])
            review = json.loads((self.root / (doc + "-review.json")).read_bytes())
            self.assertIsNone(review["data"]["decision"])
        self.assertEqual(batch.inspect(self.root, self.receipt), result)
        self.no_replay()

    def no_replay(self):
        before = len(self.calls)
        with self.assertRaises(FileExistsError):
            batch.run_mock(self.temp, self.post)
        self.assertEqual(len(self.calls), before)

    def test_gate(self):
        self.assertFalse(batch._OWNER_GRANT)
        self.assertFalse(api._LIVE_APPROVED)
        with self.assertRaises(PermissionError):
            batch._Batch(self.root, None).run()
        with patch.object(batch, "_LIVE", self.root), self.assertRaises(PermissionError):
            batch._Batch(self.root, None).run()
        with self.assertRaises(TypeError):
            batch.run_mock(self.temp, None)
        self.assertFalse(self.root.exists())

    def interrupt(self, name, phase, calls):
        action = getattr(ledger, name)

        def crash(*args, **kwargs):
            action(*args, **kwargs)
            raise Interrupted

        with patch.object(ledger, name, crash), self.assertRaises(Interrupted):
            self.run_mock()
        self.assertEqual(self.rows(), [("CLM-005", phase, 35000000)])
        self.assertEqual(len(self.calls), calls)
        self.assertTrue((self.root / "start.json").exists())
        self.assertFalse((self.root / "batch.json").exists())
        self.no_replay()

    def test_reserved(self):
        self.interrupt("reserve", "reserved", 0)

    def test_count_consumed(self):
        self.interrupt("consume_count", "count_unknown", 0)

    def test_interpretation_consumed(self):
        self.interrupt("consume_interpretation", "interpretation_unknown", 1)

    def blocked(self, phase, requests):
        result = self.run_mock()
        self.assertEqual([s["state"] for s in result["slots"].values()],
                         ["incomplete", "unattempted", "unattempted"])
        self.assertEqual(self.rows(), [("CLM-005", phase, 35000000)])
        self.assertEqual(len(self.calls), requests)
        self.assertFalse((self.root / "DOC-002-review.json").exists())
        self.no_replay()

    def test_timeout(self):
        self.fault = "timeout"
        self.blocked("interpretation_unknown", 2)

    def test_bad_receipt(self):
        self.fault = "broken"
        self.blocked("interpretation_unknown", 2)

    def test_over_limit(self):
        self.count = 12001
        self.blocked("blocked", 1)

    def test_usage(self):
        self.response["usage"]["output_tokens"] = 4001
        self.blocked("interpretation_unknown", 2)

    def test_wrong_model(self):
        self.response["model"] = "other"
        self.blocked("interpretation_unknown", 2)

    def test_duplicate_response(self):
        self.fault = "duplicate"
        result = self.run_mock()
        self.assertEqual([s["state"] for s in result["slots"].values()],
                         ["review_pending", "incomplete", "unattempted"])
        self.assertEqual(len(self.calls), 4)
        self.no_replay()

    def test_sensitive_reasoning_not_saved(self):
        self.response["output"].append(dict(type="reasoning", content="mock-sensitive-marker"))
        self.blocked("interpretation_unknown", 2)
        for p in self.root.iterdir():
            self.assertNotIn(b"mock-sensitive-marker", p.read_bytes())

    def test_capture_failure(self):
        write = batch._write

        def fault(path, value):
            if path.name.endswith("-original.json"):
                raise OSError
            return write(path, value)

        with patch.object(batch, "_write", fault):
            self.blocked("complete", 2)
        self.assertTrue((self.root / "DOC-002-interpretation-response.json").exists())

    def test_drift(self):
        with patch.dict(batch._PUBLIC, {"CustodianPrompt": "wrong"}), self.assertRaises(ValueError):
            self.run_mock()
        with patch.dict(batch.base._HISTORY, {"investigations.db": "wrong"}), self.assertRaises(ValueError):
            self.run_mock()
        self.assertFalse(self.root.exists())
        self.assertFalse(self.calls)

    def test_missing_store(self):
        self.count = 0
        self.run_mock()
        (self.root / "reservations.db").unlink()
        with self.assertRaises(FileNotFoundError):
            batch.inspect(self.root, self.receipt)
        self.no_replay()
        self.assertFalse((self.root / "reservations.db").exists())

    def test_changed_artifact(self):
        self.count = 0
        self.run_mock()
        (self.root / "start.json").write_bytes(b"{}")
        with self.assertRaises(ValueError):
            batch.inspect(self.root, self.receipt)
        self.no_replay()

    def test_missing_directory_cannot_reset_claim(self):
        self.root.with_suffix(".claimed").write_bytes(b"existing")
        self.no_replay()
        self.assertFalse(self.root.exists())

    def test_drift_between_requests(self):
        def drift(*args):
            response = self.post(*args)
            (self.root / "start.json").write_bytes(b"tampered")
            return response
        with self.assertRaises(ValueError):
            batch.run_mock(self.temp, drift)
        self.assertEqual(len(self.calls), 1)
        self.no_replay()

    def test_duplicate_slot(self):
        with patch.object(batch.base, "CASES", (batch.base.CASES[0],) * 3), self.assertRaises(ValueError):
            self.run_mock()
        self.assertFalse(self.calls)

    def test_capture_interrupted(self):
        write = batch._write

        def crash(path, value):
            if path.name.endswith("-original.json"):
                raise Interrupted
            return write(path, value)

        with patch.object(batch, "_write", crash), self.assertRaises(Interrupted):
            self.run_mock()
        self.assertTrue((self.root / "DOC-002-interpretation-response.json").exists())
        self.assertEqual(self.rows()[0][1], "complete")
        self.no_replay()
