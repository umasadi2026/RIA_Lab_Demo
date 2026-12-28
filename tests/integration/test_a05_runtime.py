"""D.3B disposable store tests. No production runtime or upstream executions."""
import json
import sqlite3
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from hashlib import sha256
from threading import Event
from unittest.mock import patch
from uuid import uuid4

from backend import investigations as states, traceability as trace
from backend.agents import a05, a05_runtime as runtime
from backend.tools import evidence_package as t05
from tests.integration import test_case_evidence as fixtures


class Runtime(unittest.TestCase):
    def setUp(self):
        self.f = fixtures.CaseReads()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()
        self.path = self.f.root / "investigations.db"

    def seed(self, n=1, *, initialize=True, **options):
        # Leave the A05 parent to the production admission transaction.
        start = self.f.start
        with patch.object(self.f, "start", lambda name, *a, **kw:
                          None if name == "A05" else start(name, *a, **kw)):
            self.f.seed(n, **options)
        self.key = self.f.key
        self.state = self.f.state
        self.history = states.get_history(self.key)
        if initialize:
            runtime.initialize()

    def run_case(self):
        return runtime.run_a05(self.key, expected_version=self.state.investigation_version,
                               claim_id=self.state.claim_id, evidence_version=self.state.evidence_version)

    def rows(self, sql, args=()):
        with closing(sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True)) as db:
            return list(db.execute(sql, args))

    def agents(self):
        return [e for e in trace.timeline(self.key, self.f.meta.run_id)
                if e.kind == "agent" and e.agent_id == "A05"]

    def empty(self, status="failed"):
        self.assertEqual(states.get_history(self.key), self.history)
        self.assertEqual(self.rows("SELECT * FROM a05_results"), [])
        self.assertEqual([e.status for e in self.agents()], ["running", status])
        self.assertIsNone(self.agents()[-1].output_ref)

    def capture(self, disposition):
        packages, results = [], []
        assemble, core = t05.assemble_evidence_package, a05._assess_with_evidence

        def observe(*a, **kw):
            raw = assemble(*a, **kw)
            packages.append(json.loads(raw.package.model_dump_json()) if raw.package else None)
            return raw

        def assess(*a, **kw):
            self.assertEqual(self.agents(), [kw["parent"]])
            with states._transaction(write=True):
                pass
            pair = core(*a, **kw)
            results.append(json.loads(pair.result.model_dump_json()))
            return pair

        with patch.object(a05, "assemble_evidence_package", side_effect=observe) as tool, \
                patch.object(a05, "_assess_with_evidence", side_effect=assess) as agent:
            rid = self.run_case()
        agent.assert_called_once()
        tool.assert_called_once()
        row, = self.rows("SELECT * FROM a05_results WHERE result_id=?", (str(rid),))
        raw, digest = row[-2:]
        self.assertEqual(sha256(raw).hexdigest(), digest)
        body = json.loads(raw)
        self.assertEqual(body["result"], results[0])
        self.assertEqual(body["package"], packages[0])
        self.assertEqual(body["format_version"], 1)
        self.assertEqual(len(body["sources"]), 9)
        r = body["result"]
        self.assertEqual(r["disposition"], disposition)
        start, end = self.agents()
        self.assertEqual(row[:-2], (r["result_id"], str(self.key), self.state.investigation_version,
                                     str(start.invocation_id), str(start.attempt_id), str(start.event_id),
                                     str(end.event_id), body["saved_version"]))
        self.assertEqual((body["start_event_id"], body["terminal_event_id"]), row[5:7])
        self.assertEqual((end.status, end.output_ref), (r["status"], str(rid)))
        self.assertTrue(all(ref.excerpt == "[omitted]" for ref in end.evidence if ref.kind == "page"))
        self.assertIsNone(end.assessment)
        self.assertFalse(r["execution_authorized"])
        self.assertTrue(r["human_approval_required"] and r["simulation_only"])
        self.assertEqual(self.rows("PRAGMA foreign_key_check"), [])
        self.assertEqual(self.rows("PRAGMA integrity_check"), [("ok",)])
        self.assertFalse(self.rows("SELECT * FROM review_requests"))
        self.assertFalse(self.rows("SELECT * FROM review_decisions"))
        if disposition != "supported":
            self.assertEqual(states.get_history(self.key), self.history)
            self.assertIsNone(body["saved_version"])
            self.assertIsNone(body["saved_evidence_version"])
            self.assertIsNone(r["correction"])
        return body

    def test_additive_compatibility(self):
        self.seed(2, reviewed=True, initialize=False)
        def original():
            tables = self.rows("SELECT name,sql FROM sqlite_schema WHERE type='table' AND name!='a05_results'")
            return [(name, sql, self.rows(f"SELECT * FROM {name}")) for name, sql in tables]
        before = original()
        runtime.initialize()
        runtime.initialize()
        states.initialize()
        trace.initialize()
        self.assertEqual(original(), before)
        self.assertEqual(self.rows("PRAGMA user_version"), [(1,)])
        self.assertEqual(self.capture("clarification_required")["result"]["reason"], "reviewed_context_only")

    def test_successors(self):
        for n in (1, 3, 4):
            with self.subTest(n=n):
                self.seed(n)
                b = self.capture("supported")
                r = b["result"]
                self.assertEqual(r["correction"]["proposed_value"], f"AUTH-460{n}")
                self.assertEqual((r["investigation_version"], r["evidence_version"],
                                  b["saved_version"], b["saved_evidence_version"]), (3, 9, 4, 10))
                history = states.get_history(self.key)
                self.assertEqual(history[:-1], self.history)
                s = history[-1]
                self.assertEqual((s.investigation_version, s.evidence_version, s.recommendation_version,
                                  s.status, s.review_status, s.decision_id),
                                 (4, 10, 1, "blocked", "approval_pending", None))
                self.assertEqual(s.task_ids, self.state.task_ids + (self.agents()[0].task_id,))
                self.assertEqual(s.evidence, tuple(dict.fromkeys(s.evidence)))
                self.assertTrue(set(self.state.evidence) <= set(s.evidence))
                self.assertEqual(s.potential_exposure_cents, self.state.potential_exposure_cents)
                self.assertEqual(s.model_dump(mode="json")["evidence"], r["evidence"])
                self.assertEqual(self.rows("SELECT count(*) FROM document_requests"), [(0,)])

    def test_blocks(self):
        for n, stop in ((1, 1), (3, 2), (5, 3), (8, 3), (9, 2)):
            with self.subTest(n=n):
                self.seed(n, stop=stop)
                b = self.capture("ineligible" if n == 9 else "clarification_required")
                self.assertEqual(b["package"] is None, stop == 1)
                if n == 8:
                    self.assertTrue(b["result"]["conflicts"])

    def test_unsupported(self):
        self.seed()
        original = t05.validate_recovery_option

        def unsupported(*args):
            return replace(original(*args), status="unsupported", reason="Unsupported option",
                           validation=None)

        with patch.object(t05, "validate_recovery_option", unsupported):
            self.capture("unsupported")

    def test_append_only(self):
        self.seed()
        self.run_case()
        original = self.rows("SELECT * FROM a05_results")
        for sql in ("DELETE FROM a05_results", "UPDATE a05_results SET digest=lower(digest)",
                    "INSERT OR REPLACE INTO a05_results SELECT * FROM a05_results"):
            with self.assertRaises(states.StorageError), states._transaction(write=True) as db:
                db.execute(sql)
        runtime.initialize()
        self.assertEqual(self.rows("SELECT * FROM a05_results"), original)

    def test_schema_mismatch(self):
        self.seed(initialize=False)
        with states._transaction(write=True) as db:
            db.execute("CREATE TABLE a05_results(old TEXT)")
            db.execute("INSERT INTO a05_results VALUES ('keep')")
        with self.assertRaises(runtime.CaptureError):
            runtime.initialize()
        self.assertEqual(self.rows("SELECT * FROM a05_results"), [("keep",)])

    def test_unbound(self):
        self.seed()
        with patch.object(a05, "_assess_with_evidence") as agent:
            for key, version, pins in ((uuid4(), 3, {}), ("private", 3, {}), (self.key, True, {}),
                                       (self.key, 2, {}), (self.key, 3, {"claim_id": "CLM-003"}),
                                       (self.key, 3, {"evidence_version": 8})):
                with self.assertRaises(runtime.CaptureError):
                    runtime.run_a05(key, expected_version=version, **pins)
            agent.assert_not_called()
        receipts = list(self.f.root.glob("a05-*.json"))
        self.assertEqual(len(receipts), 6)
        for path in receipts:
            self.assertEqual(set(json.loads(path.read_bytes())),
                             {"agent", "attempt_id", "reason", "timestamp", "duration_ms"})
        self.assertFalse(self.agents())
        self.assertEqual(states.get_history(self.key), self.history)

    def test_duplicate_supported(self):
        self.seed()
        self.run_case()
        with patch.object(a05, "_assess_with_evidence") as agent:
            for version in (3, 4):
                with self.assertRaises(runtime.CaptureError):
                    runtime.run_a05(self.key, expected_version=version)
            agent.assert_not_called()
        self.assertEqual(len(self.agents()), 2)
        self.assertEqual(len(states.get_history(self.key)), 4)

    def test_duplicate_block(self):
        self.seed(8)
        self.run_case()
        with self.assertRaisesRegex(runtime.CaptureError, "duplicate_input"):
            self.run_case()

        self.assertEqual(len(self.agents()), 2)
        self.assertEqual(states.get_history(self.key), self.history)

    def test_reused_attempt(self):
        self.seed()
        with patch.object(runtime, "uuid4", side_effect=[self.f.a02.attempt_id, uuid4(), uuid4()]), \
                self.assertRaises(runtime.CaptureError):
            self.run_case()
        self.assertFalse(self.agents())

    def test_concurrent(self):
        self.seed()
        entered, release = Event(), Event()
        actual = a05._assess_with_evidence

        def wait(*a, **kw):
            entered.set()
            if not release.wait(10):
                raise TimeoutError
            return actual(*a, **kw)

        with patch.object(a05, "_assess_with_evidence", side_effect=wait) as core, \
                ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(self.run_case)
            try:
                self.assertTrue(entered.wait(10))
                with self.assertRaisesRegex(runtime.CaptureError, "unfinished_attempt"):
                    pool.submit(self.run_case).result(timeout=10)
            finally:
                release.set()
            rid = first.result(timeout=10)
            core.assert_called_once()
        self.assertEqual(self.rows("SELECT result_id FROM a05_results"), [(str(rid),)])
        self.assertEqual(len(self.agents()), 2)

    def test_interrupted_start(self):
        self.seed()
        with patch.object(a05, "_assess_with_evidence", side_effect=SystemExit), self.assertRaises(SystemExit):
            self.run_case()
        with self.assertRaisesRegex(runtime.CaptureError, "unfinished_attempt"):
            self.run_case()
        self.assertEqual([e.status for e in self.agents()], ["running"])
        self.assertFalse(self.rows("SELECT * FROM a05_results"))

    def test_specialist_failure(self):
        self.seed()
        with patch.object(a05, "_assess_with_evidence", side_effect=OSError("private")), \
                self.assertRaisesRegex(runtime.CaptureError, "^execution_failed$"):
            self.run_case()
        self.empty()
        with self.assertRaisesRegex(runtime.CaptureError, "reconciliation_required"):
            self.run_case()

    def test_stale_result(self):
        self.seed(fault="patient")
        with self.assertRaises(runtime.CaptureError):
            self.run_case()
        self.empty("blocked")

    def test_technical_result(self):
        self.seed()
        with patch.object(t05, "get_payer_rules", side_effect=OSError), self.assertRaises(runtime.CaptureError):
            self.run_case()
        self.empty()

    def change(self, mutation):
        core = a05._assess_with_evidence

        def altered(*a, **kw):
            pair = core(*a, **kw)
            return mutation(pair) or pair

        with patch.object(a05, "_assess_with_evidence", side_effect=altered), \
                self.assertRaises(runtime.CaptureError):
            self.run_case()

    def test_changed_pair(self):
        for n, mutate in enumerate((
                lambda pair: replace(pair, package=None),
                lambda pair: replace(pair, result=pair.result.model_copy(update={"task_id": uuid4()})),
                lambda pair: replace(pair, result=pair.result.model_copy(update={"execution_authorized": True})),
                lambda pair: replace(pair, package=pair.package.model_copy(update={
                    "financial": pair.package.financial.model_copy(update={"billed_cents": 1})})),
                lambda pair: replace(pair, result=pair.result.model_copy(update={"correction":
                    pair.result.correction.model_copy(update={"proposed_value": "AUTH-4604"})})))):
            with self.subTest(n=n):
                self.seed()
                self.change(mutate)
                self.empty()
                # Each mutation needs an unprocessed input in its own store.
                if n < 4:
                    self.doCleanups()
                    self.setUp()

    def test_racing_state(self):
        self.seed()
        winner = self.state.model_copy(update={"investigation_version": 4, "evidence_version": 12})

        def advance(pair):
            states.save_state(self.key, winner, expected_version=3)

        self.change(advance)
        self.assertEqual(states.get_history(self.key), self.history + (winner,))
        self.assertFalse(self.rows("SELECT * FROM a05_results"))
        self.assertEqual(self.agents()[-1].status, "blocked")

    def test_racing_review(self):
        self.seed()

        def request(pair):
            # Simulate an independent writer with a synthetic marker only.
            with states._transaction(write=True) as db:
                db.execute("""INSERT INTO review_requests(request_id,investigation_id,version,review_type,payload)
                              VALUES (?,?,3,'fixture','{}')""", (str(uuid4()), str(self.key)))

        self.change(request)
        self.empty("blocked")
        with self.assertRaisesRegex(runtime.CaptureError, "review_activity"):
            self.run_case()

    def test_missing_receipt(self):
        self.seed()
        self.change(lambda pair: next(self.f.root.glob("t05-*-end.json")).unlink())
        self.empty()

    def test_altered_receipt(self):
        self.seed()

        def corrupt(pair):
            path = next(self.f.root.glob("t05-*-end.json"))
            content = json.loads(path.read_bytes())
            content["events"][0]["attempt_id"] = str(uuid4())
            path.write_text(json.dumps(content))

        self.change(corrupt)
        self.empty()

    def test_changed_source_pin(self):
        self.seed()
        original = runtime._pins

        def drift():
            with patch.object(runtime, "_PINS", ((runtime._PINS[0][0], "0" * 64),)):
                original()

        with patch.object(runtime, "_pins", side_effect=[None, runtime.CaptureError("source_changed")]), \
                self.assertRaises(runtime.CaptureError):
            self.run_case()
        self.empty("blocked")
        with self.assertRaisesRegex(runtime.CaptureError, "source_changed"):
            drift()

    def test_unexpected_trigger_before_admission(self):
        self.seed()
        with states._transaction(write=True) as db:
            db.execute("""CREATE TRIGGER fault BEFORE INSERT ON a05_results
                          BEGIN SELECT RAISE(ABORT,'fault'); END""")
        with self.assertRaisesRegex(runtime.CaptureError, "schema_mismatch"):
            self.run_case()
        self.assertFalse(self.agents())
        self.assertFalse(self.rows("SELECT * FROM a05_results"))

    def test_insert_abort(self):
        self.seed()

        def inject(pair):
            with states._transaction(write=True) as db:
                db.execute("""CREATE TRIGGER fault BEFORE INSERT ON a05_results
                              BEGIN SELECT RAISE(ABORT,'fault'); END""")

        self.change(inject)
        self.empty()

    def test_failure_after_terminal_insert(self):
        self.seed()
        append = runtime.trace._append
        seen = []

        def fault(db, event):
            append(db, event)
            if event.output_ref:
                seen.append((db.execute("SELECT count(*) FROM a05_results").fetchone()[0],
                             db.execute("SELECT current_version FROM investigations").fetchone()[0],
                             db.execute("SELECT terminal FROM trace_events WHERE event_id=?",
                                        (str(event.event_id),)).fetchone()[0]))
                raise trace.TraceFailure

        with patch.object(runtime.trace, "_append", fault), self.assertRaises(runtime.CaptureError):
            self.run_case()
        self.assertEqual(seen, [(1, 4, 1)])
        self.empty()
        self.assertTrue(self.rows("SELECT 1 FROM trace_events WHERE parent_id=?",
                                  (str(self.agents()[0].invocation_id),)))

    def test_terminal_unavailable(self):
        self.seed()
        append = runtime.trace._append

        def fault(db, event):
            if event.status != "running":
                raise trace.TraceFailure
            append(db, event)

        with patch.object(runtime.trace, "_append", fault), self.assertRaises(runtime.CaptureError):
            self.run_case()
        self.assertEqual(states.get_history(self.key), self.history)
        self.assertFalse(self.rows("SELECT * FROM a05_results"))
        self.assertEqual([e.status for e in self.agents()], ["running"])
        self.assertEqual(len(list(self.f.root.glob("a05-*.json"))), 1)

    def test_corrupt_insertion(self):
        self.seed()
        row = runtime._row

        def corrupt(detail):
            return row(detail)[:-1] + ("0" * 64,)

        with patch.object(runtime, "_row", corrupt), self.assertRaises(runtime.CaptureError):
            self.run_case()
        self.empty()

    def test_block_rollback(self):
        self.seed(8)
        with patch.object(runtime, "_verify", side_effect=OSError), self.assertRaises(runtime.CaptureError):
            self.run_case()
        self.empty()

    def test_no_start_without_audit(self):
        self.seed()
        with patch.object(runtime.trace, "_append", side_effect=trace.TraceFailure), \
                patch.object(a05, "_assess_with_evidence") as core, self.assertRaises(runtime.CaptureError):
            self.run_case()
        core.assert_not_called()
        self.assertFalse(self.agents())
        self.assertEqual(len(list(self.f.root.glob("a05-*.json"))), 1)

    def test_no_receipt_available(self):
        self.seed()
        with patch.object(runtime, "_root", side_effect=OSError), \
                self.assertRaisesRegex(runtime.CaptureError, "audit_unavailable"):
            runtime.run_a05(uuid4(), expected_version=1)
        self.assertFalse(self.agents())

    def test_tampered_trace_prefix(self):
        self.seed()

        def activity(pair):
            event = self.f.start("A05", "runtime")
            self.f.end(event)

        self.change(activity)
        self.empty()

    def test_post_commit_read_failure(self):
        self.seed()
        verify = runtime._verify
        calls = []

        def fault(*args):
            verify(*args)
            calls.append(True)
            if len(calls) == 2:
                raise OSError

        with patch.object(runtime, "_verify", fault), self.assertRaises(runtime.CaptureError):
            self.run_case()
        self.assertEqual(len(calls), 2)
        self.assertEqual([e.status for e in self.agents()], ["running", "succeeded"])
        self.assertEqual(len(self.rows("SELECT * FROM a05_results")), 1)
        self.assertEqual(len(list(self.f.root.glob("a05-*.json"))), 1)
        with self.assertRaises(runtime.CaptureError):
            self.run_case()
