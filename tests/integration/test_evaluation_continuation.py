"""Two untouched slots only. All execution writes go to temporary stores."""
import json
import unittest
from pathlib import Path
from unittest.mock import patch

from backend import evaluation_batch as batch, evaluation_budget as ledger
from tests.integration import test_evaluation_batch as durable
from tests.integration import test_evaluation_preflight as operator


class Continuation(unittest.TestCase):
    def setUp(self):
        self.fixture = f = durable.Durable()
        self.addCleanup(f.doCleanups)
        f.setUp()
        f.root = Path(f.temp.name) / "wp07f-untouched-mock-v1"

    def run_two(self):
        f = self.fixture
        def post(path, payload, correlation):
            status, raw = f.post(path, payload, correlation)
            if path == batch.api.CREATE:
                body = json.loads(raw)
                body["output"].insert(0, dict(type="reasoning", summary=["excluded-marker"]))
                raw = json.dumps(body).encode()
            return status, raw

        receipt = batch.run_mock(f.temp, post, continuation=True)
        return batch.inspect(f.root, receipt)

    def test_two_safe_finals(self):
        f = self.fixture
        result = self.run_two()
        self.assertEqual(result["rubric"], batch._S2)
        self.assertEqual(result["continuation"], batch._LINK)
        self.assertTrue(result["simulated"])
        self.assertNotEqual(result["batch"], batch._LINK["original_batch"])
        self.assertEqual(list(result["slots"]), ["CLM-006", "CLM-007"])
        self.assertEqual(f.rows(), [("CLM-006", "complete", 35000000), ("CLM-007", "complete", 35000000)])
        self.assertEqual([(p, d) for p, d, _, _ in f.calls],
                         [(p, d) for d in ("DOC-003", "DOC-004") for p in (batch.api.COUNT, batch.api.CREATE)])
        for slot in result["slots"].values():
            self.assertEqual(slot["state"], "review_pending")
            doc = slot["document"]
            data = json.loads((f.root / (doc + "-original.json")).read_bytes())["data"]
            self.assertEqual(data["execution"]["result"]["verification_status"], "unverified")
            self.assertEqual([e["agent_id"] for e in data["trace"] if e["kind"] == "agent"
                              and e["status"] == "succeeded"], ["A02", "A03", "A04"])
            body = json.loads((f.root / (doc + "-interpretation-response.json")).read_bytes())["data"]["body"]
            self.assertEqual(body["revision"], "safe-final-v1")
            self.assertTrue(body["prohibited_fields_excluded"])
            self.assertIsNone(json.loads((f.root / (doc + "-review.json")).read_bytes())["data"]["decision"])
        for p in f.root.iterdir():
            self.assertNotIn(b"excluded-marker", p.read_bytes())
        with self.assertRaises(FileExistsError):
            self.run_two()
        self.assertEqual(len(f.calls), 4)
        batch._check_continuation()

    def test_ledger_and_scope(self):
        f = self.fixture
        session = batch._Batch(f.root, f.post, continuation=True)
        with self.assertRaises(ledger.Rejected):
            session.execute(ledger.Case("CLM-005", "DOC-002"))
        for pair in (("CLM-002", "DOC-001"), ("CLM-006", "DOC-004"), ("CLM-007", "DOC-005")):
            with self.assertRaises(ledger.Rejected):
                ledger.Case(*pair)
        with batch.states._evaluation_root.set(f.root):
            ledger.initialize(continuation=True)
            with self.assertRaises(ledger.StoreError):
                ledger.initialize()
            with self.assertRaises(ledger.Rejected):
                ledger.reserve(batch.base.CASES[0])
            ledger.reserve(batch.base.CASES[1])
            with patch.object(ledger, "CONTINUATION_NANOS", 69999999), self.assertRaises(ledger.Rejected):
                ledger.reserve(batch.base.CASES[2])
            ledger.reserve(batch.base.CASES[2])
            with self.assertRaises(ledger.Rejected):
                ledger.reserve(batch.base.CASES[1])
        self.assertEqual(sum(r[2] for r in f.rows()), 70000000)
        self.assertFalse(f.calls)

    def test_predecessor_mismatch_blocks_before_creation(self):
        with patch.dict(batch._LINK, marker="invalid"), self.assertRaises(ValueError):
            self.run_two()
        self.assertFalse(self.fixture.root.exists())
        self.assertFalse(self.fixture.calls)

    def test_timeout_stops_without_retry(self):
        f = self.fixture
        f.fault = "timeout"
        result = self.run_two()
        self.assertEqual([s["state"] for s in result["slots"].values()], ["incomplete", "unattempted"])
        self.assertEqual(f.rows(), [("CLM-006", "interpretation_unknown", 35000000)])
        with self.assertRaises(FileExistsError):
            self.run_two()
        self.assertEqual(len(f.calls), 2)


class OwnerGate(unittest.TestCase):
    def setUp(self):
        self.fixture = f = operator.OperatorPreflight()
        self.addCleanup(f.doCleanups)
        f.setUp()
        self.addCleanup(f.tearDown)
        self.entry = f.entry
        self.entry._LIVE = batch._LIVE  # read-only predecessor
        self.entry._CONTINUATION = f.root
        self.entry.sys.argv = ["operator", "--owner-continuation"]
        f.input.side_effect = [batch._S2, batch._TWO_CONFIRM]

    def invoke(self):
        with patch.object(self.entry, "_CONTINUATION_GRANT", True):
            self.entry.owner_main()

    def test_default_disabled_and_no_old_authority(self):
        self.assertFalse(batch._CONTINUATION_GRANT or batch._OWNER_GRANT)
        with self.assertRaises(PermissionError):
            self.entry.owner_main()
        self.entry.sys.argv = ["operator", "--owner-live"]
        with self.assertRaises(PermissionError):
            self.invoke()
        self.fixture.input.assert_not_called()

    def test_receipt_cancel_credentials(self):
        f = self.fixture
        for answers in ([batch.base._RECEIPT], [batch._S2, ""], [batch._S2, batch._CONFIRM]):
            f.input.side_effect = answers
            with self.assertRaises(PermissionError):
                self.invoke()
        for env in ({}, {"OPENAI_API_KEY": " "}):
            f.env.clear()
            f.env.update(env)
            f.input.side_effect = [batch._S2, batch._TWO_CONFIRM]
            with self.assertRaises(PermissionError):
                self.invoke()
        self.assertFalse(list(f.folder.iterdir()))
        f.https.assert_not_called()

    def test_owner_entry_mock_only(self):
        f = self.fixture
        calls = []

        class OfflineConnection:
            def request(inner, method, path, payload, headers):
                doc = json.loads(json.loads(payload)["input"])["document_id"]
                calls.append((path, doc, headers["Authorization"] == "Bearer " + f.secret))
                raise TimeoutError

            def close(inner):
                pass

        with patch("http.client.HTTPSConnection", return_value=OfflineConnection()):
            self.invoke()
        self.assertEqual(calls, [(batch.api.COUNT, "DOC-003", True)])
        manifest = batch.inspect(f.root, f.out.getvalue().split()[-1])
        self.assertEqual(manifest["rubric"], batch._S2)
        self.assertEqual(list(manifest["slots"]), ["CLM-006", "CLM-007"])
        f.input.side_effect = [batch._S2, batch._TWO_CONFIRM]
        with self.assertRaises(FileExistsError):
            self.invoke()
        self.assertFalse(self.entry._CONTINUATION_GRANT)
        f.https.assert_not_called()
