"""WP13 rollback-journal overlap and diagnostic controls on disposable stores."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, nullcontext, redirect_stderr
from io import StringIO
import json
import sqlite3
from threading import Event
import time
import unittest
from unittest.mock import patch
from uuid import UUID

from backend import api, investigations as states, workflow
from tests.integration import test_wp12b as prior


class Storage(unittest.TestCase):
    setUp = prior.Workbench.setUp
    request = prior.Workbench.request
    start = prior.Workbench.start

    def overlap(self, target, activity):
        case = self.start()
        record = self.request(prior.BASE+"/review", body=prior.review(case))
        self.request(prior.BASE+"/resume", body=prior.resume(record))
        path = prior.BASE+"/activity?investigation_id="+case["investigation_id"] if activity else "/cases"
        writer, reader, committing = Event(), Event(), Event()
        elapsed = []
        connect = sqlite3.connect

        class Probe(sqlite3.Connection):
            tag = None

            def execute(db, sql, *args):
                cursor = super().execute(sql, *args)
                if "INSERT INTO a03_results" in sql:
                    db.tag = "save"
                if "INSERT INTO trace_events" in sql:
                    e = json.loads(args[0][-1])
                    if (e["agent_id"], e["kind"], e["status"]) == ("A03", "agent", "succeeded"):
                        db.tag = "terminal"
                if "INSERT INTO workflow_events" in sql and args[0][1] == "A03":
                    db.tag = args[0][2]
                return cursor

            def __exit__(db, *args):
                if db.tag != target or args[0] is not None:
                    return super().__exit__(*args)
                writer.set()
                self.assertTrue(reader.wait(4))
                began = time.monotonic()
                committing.set()
                result = super().__exit__(*args)
                elapsed.append(time.monotonic() - began)
                return result

        module, name = (api, "_decision") if activity else (api.ops, "_journal")
        original = getattr(module, name)

        def during_read(db, *args):
            if writer.is_set() and not reader.is_set():
                self.assertTrue(db.in_transaction)
                reader.set()
                self.assertTrue(committing.wait(4))
                time.sleep(.045)  # Hold the acquired shared lock into the real commit.
            return original(db, *args)

        def probe(path, **kwargs):
            return connect(path, factory=Probe, **kwargs)

        failed = target == "failed"
        fault = patch.object(workflow.a03_runtime, "run_a03", side_effect=OSError()) if failed else nullcontext()
        with (patch.object(sqlite3, "connect", probe), patch.object(module, name, during_read),
              fault, ThreadPoolExecutor(1) as pool):
            job = pool.submit(self.start, "/cases/CLM-005", 503 if failed else 200)
            self.assertTrue(writer.wait(6))
            data = self.request(path)
            job.result()
        self.assertEqual(len(elapsed), 1)
        self.assertGreaterEqual(elapsed[0], .04)
        if activity:
            self.assertTrue(any(e.get("supervisor_decision") for e in data["events"]))
        else:
            self.assertEqual(len(data), 10)
        self.assertEqual(self.request("/cases/CLM-005")["status"], "held" if failed else "verify_document")
        with closing(connect(self.db)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM workflow_events WHERE step='A03' AND phase=?",
                                        ("failed" if failed else "done",)).fetchone()[0], 1 if failed else 2)
        print(path.split("?")[0], target, round(elapsed[0]*1000), "ms")

    def test_list_overlap(self):
        self.overlap("save", False)

    def test_activity_overlap(self):
        self.overlap("done", True)

    def test_terminal_overlap(self):
        self.overlap("terminal", False)

    def test_failure_overlap(self):
        self.overlap("failed", True)

    def test_list_failure(self):
        self.overlap("failed", False)

    def test_list_done(self):
        self.overlap("done", False)

    def test_activity_save(self):
        self.overlap("save", True)

    def test_activity_terminal(self):
        self.overlap("terminal", True)

    def test_real_denial_and_secondary_failure(self):
        original = workflow.a03_runtime.run_a03
        log = StringIO()
        with closing(sqlite3.connect(self.db, check_same_thread=False)) as db:
            def block_after_save(*args, **kwargs):
                answer = original(*args, **kwargs)
                db.execute("BEGIN")
                db.execute("SELECT * FROM investigations").fetchall()
                return answer

            with redirect_stderr(log), patch.object(workflow.a03_runtime, "run_a03", block_after_save):
                response = self.start("/cases/CLM-002", 503)
                self.assertEqual(set(response), {"code", "message"})
            db.rollback()
            self.assertEqual(db.execute("SELECT phase FROM workflow_events WHERE step='A03'").fetchall(),
                             [("start",)])
            self.assertEqual(db.execute("SELECT count(*) FROM a03_results").fetchone(), (1,))
            self.assertEqual(db.execute("SELECT count(*) FROM review_requests").fetchone(), (0,))
        events = [json.loads(line) for line in log.getvalue().splitlines()]
        self.assertEqual([e["operation"] for e in events], ["a03_done", "workflow_failure"])
        self.assertEqual(len({UUID(e["correlation_id"]) for e in events}), 1)
        for e in events:
            self.assertEqual((e["mode"], e["phase"], e["sqlite_name"], e["sqlite_code"]),
                             ("write", "commit", "SQLITE_BUSY", 5))
            self.assertGreaterEqual(e["elapsed_ms"], 4500)
        self.assertNotIn("CLM", log.getvalue())
        self.assertNotIn("SQLITE", str(response))
        self.assertEqual(self.request("/cases/CLM-002")["status"], "held")
        self.assertEqual(self.start("/cases/CLM-002")["status"], "inspection_only")
        print(log.getvalue())

    def test_diagnostic_fallback(self):
        with (states._evaluation_root.set(self.root / "absent"), patch.object(states.sys, "stderr") as sink,
              patch.object(states.os, "write") as fallback):
            sink.write.side_effect = OSError("internal-secret")
            with self.assertRaises(states.StorageError):
                with states._transaction():
                    self.fail()
            fallback.assert_called_once()
            raw = fallback.call_args.args[1]
            self.assertTrue(json.loads(raw)["diagnostic_sink_failed"])
            self.assertNotIn(b"internal-secret", raw)
