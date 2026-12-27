import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch, Mock
from uuid import UUID

from backend import document_reviews, evaluation_rehearsal as sim, evaluation_budget as ledger
from backend.tools.documents import extract_pdf_text
from tests.unit import test_documents_rules as pdf


class Rehearsal(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("socket.socket.connect", side_effect=AssertionError("offline")))
        self.root = self.enterContext(sim.rehearsal())

    def batch(self, fault=None):
        self.receipt = sim.run_batch(fault=fault)
        return sim.verify(self.receipt)

    def test_capture(self):
        batch = self.batch()
        records = [sim._read(r) for r in batch["artifacts"]]
        self.assertEqual(list(batch["slots"].values()), ["review_pending"] * 3, records[1].get("error"))
        self.assertEqual(records[0]["claim"], "CLM-002")
        self.assertTrue(records[0]["retrospective"])
        self.assertEqual(len(records), 7)
        for case, data, pending in zip(sim.CASES, records[1::2], records[2::2]):
            self.assertEqual((data["claim"], data["document"]), (case.claim, case.document))
            self.assertEqual([e["phase"] for e in data["exchanges"]],
                             ["count_unknown", "interpretation_unknown"])
            self.assertEqual(data["exchanges"][1]["cost_nanos"], 200000)
            self.assertEqual(data["phase"], "complete")
            self.assertEqual([e["kind"] for e in data["exchanges"]], ["count", "interpretation"])
            self.assertEqual(data["execution"]["attempts"][0]["reply"]["raw"],
                             data["exchanges"][1]["body"])
            self.assertEqual(data["reserved_nanos"], 35000000)
            self.assertEqual(len(data["pins"]), 9)
            self.assertEqual(len(data["versions"]), 4)
            run = data["execution"]
            self.assertTrue(run["sources"][0]["page_hashes"])
            self.assertEqual(run["result"]["grounding"], "supported")
            self.assertEqual(run["result"]["verification_status"], "unverified")
            self.assertTrue(run["result"]["interpretations"][0]["decisions"][0]["passages"])
            self.assertEqual([e["agent_id"] for e in data["trace"]
                              if e["kind"] == "agent" and e["status"] == "succeeded"],
                             ["A02", "A03", "A04"])
            self.assertIsNone(document_reviews.current_decision(UUID(pending["request"])))
            self.assertIsNone(pending["downstream"])
            self.assertEqual(pending["original"], batch["artifacts"][records.index(data)]["sha256"])
        self.assertEqual(sum(d["reserved_nanos"] for d in records[1::2]), 105000000)
        with self.assertRaises(FileExistsError):
            sim.run_batch()
        ledger.initialize()
        for case in sim.CASES:
            with self.assertRaises(ledger.Rejected):
                ledger.reserve(case)

    def blocked(self, fault, phase):
        batch = self.batch(fault)
        self.assertEqual(list(batch["slots"].values()), ["blocked", "unattempted", "unattempted"])
        data = sim._read(batch["artifacts"][1])
        self.assertEqual(data["phase"], phase)
        self.assertIn("error", data)
        self.assertEqual(len(data["exchanges"]), 1 if fault == "count_timeout" else 2)
        ledger.initialize()
        with self.assertRaises(ledger.Rejected):
            ledger.reserve(sim.CASES[0])
        self.assertIsNone(ledger.status(sim.CASES[1]))

    def test_count_timeout(self):
        self.blocked("count_timeout", "count_unknown")

    def test_timeout(self):
        self.blocked("timeout", "interpretation_unknown")

    def test_malformed(self):
        self.blocked("malformed", "complete")

    def test_usage(self):
        self.blocked("usage", "blocked")

    def test_missing_capture(self):
        seal = sim._seal

        def fail(name, data):
            if name == "DOC-002.json":
                raise OSError("offline capture fault")
            return seal(name, data)

        with patch.object(sim, "_seal", fail):
            batch = self.batch()
        self.assertEqual(list(batch["slots"].values()), ["blocked:OSError", "unattempted", "unattempted"])
        self.assertEqual(ledger.status(sim.CASES[0]), "complete")
        self.assertIsNone(ledger.status(sim.CASES[1]))

    def test_tamper(self):
        batch = self.batch("timeout")
        path = self.root / "DOC-002.json"
        with self.assertRaises(FileExistsError):
            sim._seal(path.name, {})
        with self.assertRaises(ValueError):
            sim.verify(self.receipt | {"sha256": "0" * 64})
        path.write_bytes(b"{}")
        with self.assertRaises(ValueError):
            sim.verify(self.receipt)
        path.unlink()
        with self.assertRaises(ValueError):
            sim.verify(self.receipt)

    def test_concurrent(self):
        with ThreadPoolExecutor(2) as pool:
            jobs = [pool.submit(sim.run_batch, fault="timeout") for _ in range(2)]
        self.assertEqual(sum(isinstance(j.exception(), FileExistsError) for j in jobs), 1)
        self.assertEqual(ledger.status(sim.CASES[0]), "interpretation_unknown")

    def test_changed_source(self):
        pins = sim._sources()
        with patch.object(sim, "_sources", side_effect=[pins, {}]), patch.object(sim, "_exchange") as send:
            batch = self.batch()
        send.assert_not_called()
        self.assertEqual(batch["slots"]["CLM-005"], "blocked")

    def test_drift_between_requests(self):
        pins = sim._sources()
        with patch.object(sim, "_sources", side_effect=[pins, pins, {}]):
            batch = self.batch()
        original = sim._read(batch["artifacts"][1])
        self.assertEqual(original["phase"], "counted")
        self.assertEqual([e["kind"] for e in original["exchanges"]], ["count"])
        self.assertEqual(batch["slots"]["CLM-006"], "unattempted")

    def test_unexpected_scope(self):
        prior = Mock(saved_version=3)
        prior.result.suggested_next_step = "A04"
        prior.result.pending_documents = ("DOC-002", "DOC-003")
        with patch.object(sim.a03_runtime, "run_a03", return_value=prior), patch.object(
                sim.a04_runtime, "run_a04") as run:
            self.assertEqual(self.batch()["slots"]["CLM-005"], "blocked")
        run.assert_not_called()
        self.assertIsNone(ledger.status(sim.CASES[0]))

    def test_no_review_on_failed_capture(self):
        with patch.object(sim.a04_runtime, "request_review") as review:
            self.batch("malformed")
        review.assert_not_called()

    def test_history_drift(self):
        with patch.dict(sim._HISTORY, {"investigations.db": "0" * 64}), self.assertRaises(ValueError):
            self.batch()
        self.assertIsNone(ledger.status(sim.CASES[0]))

    def test_scope(self):
        for n in (1, 2, 3, 4, 8, 9, 10):
            with self.assertRaises(ledger.Rejected):
                ledger.Case(f"CLM-{n:03}", "DOC-001" if n == 2 else "DOC-002")
        with self.assertRaises(ledger.Rejected):
            ledger.Case("CLM-005", "DOC-003")
        with self.assertRaises(ledger.Rejected):
            ledger.Case("CLM-005", "DOC-005")


class Controls(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("socket.socket.connect", side_effect=AssertionError("offline")))
        self.send = self.enterContext(patch.object(sim, "_exchange"))
        self.addCleanup(self.send.assert_not_called)

    def test_policy(self):
        extracted = extract_pdf_text("DOC-005")
        self.assertEqual(extracted.status, "ok")
        self.assertTrue(extracted.pages[0].text.strip())
        self.assertEqual(extracted.pages[0].document_id, "DOC-005")

    def test_isolated_faults(self):
        fixture = pdf.DocumentTests()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        self.assertEqual(extract_pdf_text("DOC-999").status, "not_found")
        self.assertEqual(extract_pdf_text("DOC-001").error, "missing_pdf")
        fixture.pdf.write_bytes(pdf.fixture_pdf())
        with patch("pathlib.Path.read_bytes", side_effect=PermissionError):
            self.assertEqual(extract_pdf_text("DOC-001").error, "unreadable_pdf")
        with patch("backend.tools.documents._reader", return_value=None):
            self.assertEqual(extract_pdf_text("DOC-001").error, "reader_unavailable")
        fixture.pdf.write_bytes(b"corrupt")
        self.assertEqual(extract_pdf_text("DOC-001").error, "corrupt_pdf")
        fixture.pdf.write_bytes(pdf.fixture_pdf("", ""))
        self.assertEqual(extract_pdf_text("DOC-001").error, "no_extractable_text")
