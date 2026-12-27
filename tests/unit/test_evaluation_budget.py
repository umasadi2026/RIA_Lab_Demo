"""No live credentials, transport, production stores or observation payloads."""
import sqlite3
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from unittest.mock import patch

from backend import evaluation_budget as budget


class OfflineBudget(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(budget, "_RUNTIME", self.root))
        self.enterContext(patch("socket.socket.connect", side_effect=AssertionError("offline")))
        self.db = self.root / "evaluation" / "wp07f_offline.db"
        self.cases = [budget.Case(f"CLM-00{i}", f"DOC-00{i-3}") for i in (5, 6, 7)]
        self.case = self.cases[0]
        budget.initialize()

    def interpret(self, case):
        budget.consume_interpretation(case, model="gpt-6.1-terra", max_output=4000)

    def counted(self, case):
        budget.reserve(case)
        budget.consume_count(case)
        budget.record_count(case, 12000)

    def test_fixed_scope(self):
        for pair in (("CLM-002", "DOC-001"), ("CLM-005", "DOC-003"),
                     ("CLM-005", "DOC-005"), ("CLM-009", "DOC-002"),
                     ("CLM-007 ", "DOC-004"), (None, "DOC-004")):
            with self.subTest(pair=pair), self.assertRaises(budget.Rejected):
                budget.Case(*pair)
        with self.assertRaises(budget.Rejected):
            budget.reserve(("CLM-005", "DOC-002"))

    def test_storage_boundary(self):
        sentinel = self.root / "investigations.db"
        sentinel.write_bytes(b"retained")
        budget.reserve(self.case)
        self.assertEqual(sentinel.read_bytes(), b"retained")
        self.db.unlink()
        self.db.hardlink_to(sentinel)
        with self.assertRaises(budget.StoreError):
            budget.initialize()
        self.assertEqual(sentinel.read_bytes(), b"retained")

    def test_unrelated_database(self):
        self.db.unlink()
        with sqlite3.connect(self.db) as db:
            db.execute("CREATE TABLE other (id INTEGER)")
        db.close()
        before = self.db.read_bytes()
        with self.assertRaises(budget.StoreError):
            budget.initialize()
        self.assertEqual(self.db.read_bytes(), before)

    def test_three_fixed_allocations(self):
        for case in self.cases:
            self.counted(case)
            self.interpret(case)
            budget.record_usage(case, inputs=12000, outputs=4000)
            self.assertEqual(budget.status(case), "complete")
        with sqlite3.connect(self.db) as db:
            self.assertEqual(db.execute("SELECT count(*),min(nanos),sum(nanos) FROM offline_wp07f"
                                        ).fetchone(), (3, 35000000, 105000000))
        db.close()
        with self.assertRaisesRegex(budget.Rejected, "Aggregate"):
            budget.reserve(self.case)

    def test_aggregate_guard_independent_of_scope(self):
        budget.reserve(self.case)
        with patch.object(budget, "TOTAL_NANOS", 69999999), self.assertRaises(budget.Rejected):
            budget.reserve(self.cases[1])
        self.assertIsNone(budget.status(self.cases[1]))

    def test_duplicate_and_order(self):
        with self.assertRaises(budget.Rejected):
            budget.consume_count(self.case)
        budget.reserve(self.case)
        for action in (budget.reserve, self.interpret):
            with self.assertRaises(budget.Rejected):
                action(self.case)
        self.assertEqual(budget.status(self.case), "reserved")

    def test_concurrent_each_slot(self):
        def race(action):
            barrier = Barrier(2)

            def run():
                barrier.wait(timeout=5)
                try:
                    action(self.case)
                    return True
                except budget.Rejected:
                    return False

            with ThreadPoolExecutor(2) as pool:
                futures = [pool.submit(run) for _ in range(2)]
                self.assertEqual(sorted(f.result() for f in futures), [False, True])

        race(budget.reserve)
        race(budget.consume_count)
        budget.record_count(self.case, 20)
        race(self.interpret)

    def test_unknown_after_restart(self):
        budget.reserve(self.case)
        budget.consume_count(self.case)
        other = self.cases[1]
        self.counted(other)
        self.interpret(other)
        budget.initialize()
        self.assertEqual(budget.status(self.case), "count_unknown")
        self.assertEqual(budget.status(other), "interpretation_unknown")
        for case in (self.case, other):
            for action in (budget.reserve, budget.consume_count, self.interpret):
                with self.assertRaises(budget.Rejected):
                    action(case)

    def test_completed_restart_no_replay(self):
        self.counted(self.case)
        self.interpret(self.case)
        budget.record_usage(self.case, inputs=12000, outputs=10)
        budget.initialize()
        for action in (budget.reserve, budget.consume_count, self.interpret):
            with self.assertRaises(budget.Rejected):
                action(self.case)
        with self.assertRaises(budget.Rejected):
            budget.record_usage(self.case, inputs=12000, outputs=10)

    def test_invalid_counts_terminal(self):
        for case, tokens in zip(self.cases, (12001, 0, True)):
            budget.reserve(case)
            budget.consume_count(case)
            with self.assertRaises(budget.Rejected):
                budget.record_count(case, tokens)
            with self.assertRaises(budget.Rejected):
                budget.record_count(case, 1)
            with self.assertRaises(budget.Rejected):
                self.interpret(case)
            self.assertEqual(budget.status(case), "blocked")

    def test_profile_locked(self):
        self.counted(self.case)
        for model, limit in (("fallback", 4000), (budget.MODEL, 4001), (budget.MODEL, True)):
            with self.assertRaises(budget.Rejected):
                budget.consume_interpretation(self.case, model=model, max_output=limit)
        self.assertEqual(budget.status(self.case), "counted")

    def test_unknown_or_excess_usage_terminal(self):
        for case, usage in zip(self.cases, ((12000, None), (12000, 4001), (11999, 10))):
            self.counted(case)
            self.interpret(case)
            with self.assertRaises(budget.Rejected):
                budget.record_usage(case, inputs=usage[0], outputs=usage[1])
            self.assertEqual(budget.status(case), "blocked")
            with self.assertRaises(budget.Rejected):
                self.interpret(case)

    def test_no_live_switch_or_transport(self):
        with self.assertRaises(TypeError):
            budget.reserve(self.case, live=True)
        self.assertFalse(hasattr(budget, "dispatch"))
        self.assertIsNone(budget.status(self.case))
