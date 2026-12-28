"""D.3C. All damage, assessment and inspection use disposable stores."""
import json
import os
import sqlite3
import subprocess
import sys
import unittest
from contextlib import closing
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

from backend import investigations as states
from backend.agents import a05_runtime as runtime
from tests.integration import test_a05_runtime as capture
from tests.unit import test_a05 as specialist


def fingerprint(root):
    return {p.name: sha256(p.read_bytes()).hexdigest() for p in root.iterdir() if p.is_file()}


# A emits the independently observed bodies only to the parent via stdout.
_WRITER = """
import json, os, sys
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import patch
from backend.agents import a05
from backend.tools import evidence_package as t05
from tests.integration import test_case_evidence as fixtures, test_a05_runtime as capture

case = capture.Runtime()
with patch.object(fixtures, 'TemporaryDirectory', return_value=nullcontext(Path(sys.argv[1]))):
    case.setUp()
case.seed()
observed = {}
core = a05._assess_with_evidence
def observe_tool(*a, **kw):
    assert 'package' not in observed
    raw = t05.assemble_evidence_package(*a, **kw)
    observed['package'] = raw.package.model_dump_json()
    return raw
def observe_core(*a, **kw):
    assert 'result' not in observed
    pair = core(*a, **kw)
    observed['result'] = pair.result.model_dump_json()
    return pair
with patch.object(a05, 'assemble_evidence_package', observe_tool), patch.object(a05, '_assess_with_evidence', observe_core):
    result_id = case.run_case()
case.doCleanups()
print(json.dumps(dict(pid=os.getpid(), result_id=str(result_id), **observed)))
"""

_READER = """
import json, os, sys
from pathlib import Path
from uuid import UUID
from backend import investigations as states
from backend.agents import a05, a05_runtime as runtime
from backend.tools import evidence_package as t05
states._RUNTIME = Path(sys.argv[1])
rid = UUID(sys.argv[2])
def forbidden(*args, **kwargs):
    raise SystemExit(91)
runtime.run_a05 = a05.assess_recovery = a05._assess_with_evidence = a05._assess = forbidden
a05.assemble_evidence_package = t05.assemble_evidence_package = t05._assemble = t05.get_case_evidence = forbidden
history = runtime.get_assessment(rid, purpose='historical')
current = runtime.get_assessment(rid, purpose='current_review')
assert current.record == history.record and current.digest == history.digest
print(json.dumps(dict(pid=os.getpid(), result=history.record.result.model_dump_json(),
                      package=history.record.package.model_dump_json(), digest=history.digest,
                      purpose=current.purpose)))
"""


class Restart(unittest.TestCase):
    def test_fresh_interpreters(self):
        def launch(code, *args):
            proc = subprocess.run([sys.executable, "-B", "-c", code, *args],
                                  stdin=subprocess.DEVNULL, capture_output=True, timeout=45)
            self.assertEqual(proc.returncode, 0, proc.stderr[-500:])
            return json.loads(proc.stdout)

        with TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            writer = launch(_WRITER, str(root))  # run() waits for process exit.
            before = fingerprint(root)
            reader = launch(_READER, str(root), writer["result_id"])
            self.assertEqual(before, fingerprint(root))
            self.assertEqual(len({writer["pid"], reader["pid"], os.getpid()}), 3)
            self.assertEqual(reader["purpose"], "current_review")
            with closing(sqlite3.connect((root / "investigations.db").as_uri() + "?mode=ro", uri=True)) as db:
                raw, digest = db.execute("SELECT payload,digest FROM a05_results WHERE result_id=?",
                                         (writer["result_id"],)).fetchone()
            self.assertEqual(sha256(raw).hexdigest(), digest)
            self.assertEqual(reader["digest"], digest)
            for key in ("result", "package"):
                expected, actual = writer[key].encode(), reader[key].encode()
                self.assertEqual(sha256(expected).digest(), sha256(actual).digest())
                self.assertEqual(json.loads(expected), json.loads(raw)[key])
                self.assertEqual(actual, expected)
            print(f"Restart writer={writer['pid']} exit=0 reader={reader['pid']} exit=0 "
                  f"checker={os.getpid()} equal bytes, unchanged store, execution disabled")


class Retrieval(unittest.TestCase):
    def seed(self, n=1, **kw):
        self.case = capture.Runtime()
        self.addCleanup(self.case.doCleanups)
        self.case.setUp()
        if n == 10:
            case = self.case
            start = case.f.start
            with patch.object(case.f, "start", lambda agent, *args, **opts:
                              None if agent == "A05" else start(agent, *args, **opts)):
                specialist.Assessment().paid_history(case.f, "CLM-010")
            case.key, case.state = case.f.key, case.f.state
            runtime.initialize()
        else:
            self.case.seed(n, **kw)
        self.rid = self.case.run_case()
        self.root, self.key = self.case.f.root, self.case.key

    def read(self, current=False, **pins):
        return runtime.get_assessment(self.rid, purpose="current_review" if current else "historical", **pins)

    def denied(self):
        before = fingerprint(self.root)
        for current in (False, True):
            with self.assertRaises(runtime.CaptureError):
                self.read(current)
        self.assertEqual(fingerprint(self.root), before)

    def test_supported(self):
        for n, ar in ((1, 1), (3, 2), (4, 3)):
            with self.subTest(n=n):
                self.seed(n)
                before = fingerprint(self.root)
                history = self.read()
                handoff = self.read(True, investigation_id=self.key, claim_id=f"CLM-{n:03}",
                                    input_version=3, evidence_version=9, saved_version=4,
                                    saved_evidence_version=10)
                self.assertIsInstance(history, runtime.HistoricalAssessment)
                self.assertEqual(history.purpose, "historical")
                self.assertIsInstance(handoff, runtime.CitedReviewHandoff)
                self.assertEqual(handoff.record, history.record)
                self.assertEqual(handoff.digest, history.digest)
                self.assertTrue(handoff.inspection_only and handoff.simulation_only and handoff.human_approval_required)
                self.assertFalse(handoff.execution_authorized or history.execution_authorized)
                self.assertIsNone(handoff.request_id)
                self.assertIsNone(handoff.decision_id)
                r, p = handoff.record.result, handoff.record.package
                self.assertEqual((r.correction.source.source_id, r.correction.proposed_value),
                                 (f"AR-{ar:03}", f"AUTH-460{n}"))
                self.assertEqual((r.billed_cents, r.expected_payment_cents, r.paid_amount_cents,
                                  r.potential_exposure_cents), (120000, 80000, 0, 80000))
                self.assertEqual((r.policy_reference.source_id, p.policy.original.page_number), ("DOC-005", 1))
                self.assertEqual(len(p.policy.rules), 9)
                self.assertIsNone(r.correction.original_value)
                self.assertFalse(self.case.rows("SELECT * FROM review_requests"))
                self.assertEqual(fingerprint(self.root), before)

    def test_business_blocks(self):
        for n in (2, 5, 6, 7, 8, 9, 10):
            with self.subTest(n=n):
                self.seed(n, **({"stop": 2} if n == 9 else {}))
                r = self.read().record.result
                self.assertEqual(r.disposition, "ineligible" if n > 8 else "clarification_required")
                self.assertIsNone(r.correction)
                if n == 8:
                    self.assertTrue(r.conflicts)
                elif n < 8:
                    self.assertTrue(r.gaps)
                else:
                    self.assertEqual(r.potential_exposure_cents, 0)
                with self.assertRaises(runtime.CaptureError):
                    self.read(True)

    def test_restricted(self):
        self.seed(2, reviewed=True)
        history = self.read().record
        self.assertEqual(history.result.reason, "reviewed_context_only")
        self.assertEqual(history.package.policy.validation_status, "not_evaluated")
        self.assertEqual(len(history.package.authorization.persisted.review_binding.statements), 4)
        with self.assertRaises(runtime.CaptureError):
            self.read(True)

    def test_absence(self):
        self.seed(stop=1)
        self.assertIsNone(self.read().record.package)
        with self.assertRaises(runtime.CaptureError):
            self.read(True)

    def test_unknown_or_malformed(self):
        self.seed()
        for key in (uuid4(), str(self.rid), None):
            self.rid = key
            self.denied()

    def test_pin_isolation(self):
        self.seed()
        first, other = self.key, self.rid
        self.case.seed(3)
        rid = self.case.run_case()
        self.assertNotEqual(rid, other)
        for field, wrong in (("investigation_id", self.case.key), ("claim_id", "CLM-003"),
                             ("run_id", uuid4()), ("task_id", uuid4()), ("attempt_id", uuid4()),
                             ("invocation_id", uuid4()), ("terminal_event_id", uuid4()),
                             ("input_version", 4), ("evidence_version", 10), ("saved_version", 3),
                             ("saved_evidence_version", 9)):
            for purpose in (False, True):
                with self.subTest(field=field), self.assertRaisesRegex(runtime.CaptureError, "wrong_binding"):
                    self.read(purpose, **{field: wrong})
        self.assertEqual(self.read(True, investigation_id=first).record.result.claim_id, "CLM-001")
        self.rid = rid
        with self.assertRaises(runtime.CaptureError):
            self.read(True, investigation_id=first)

    def history_only(self):
        before = fingerprint(self.root)
        self.assertEqual(self.read().purpose, "historical")
        with self.assertRaises(runtime.CaptureError):
            self.read(True)
        self.assertEqual(fingerprint(self.root), before)

    def test_superseded(self):
        self.seed()
        s = states.get_state(self.key)
        states.save_state(self.key, s.model_copy(update={"investigation_version": 5, "evidence_version": 11}),
                          expected_version=4)
        self.history_only()

    def test_review_without_state_change(self):
        self.seed()
        # Independent lifecycle marker in the disposable store only.
        self.damage("review_requests", """INSERT INTO review_requests
            (request_id,investigation_id,version,review_type,payload) VALUES (?,?,4,'fixture','{}')""",
                    (str(uuid4()), str(self.key)))
        self.history_only()

    def test_pending_execution(self):
        self.seed()
        self.case.f.start("A05", "runtime")
        self.history_only()

    def test_source_drift(self):
        self.seed()
        with patch.object(runtime, "resolve_source", side_effect=FileNotFoundError):
            self.history_only()

    def test_no_storage(self):
        self.seed()
        with TemporaryDirectory() as other, patch.object(states, "_RUNTIME", Path(other).resolve()):
            self.denied()
            self.assertFalse(list(Path(other).iterdir()))

    def damage(self, table, sql, args=()):
        # Simulate offline damage only in the temporary fixture. Keep the schema
        # identical so the record checks themselves must detect the discrepancy.
        with closing(sqlite3.connect(self.case.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            guards = list(db.execute("SELECT name,sql FROM sqlite_schema WHERE type='trigger' AND tbl_name=?",
                                     (table,)))
            for name, _ in guards:
                db.execute(f'DROP TRIGGER "{name}"')
            db.execute(sql, args)
            for _, ddl in guards:
                db.execute(ddl)

    def test_missing_detail(self):
        self.seed()
        self.damage("a05_results", "DELETE FROM a05_results")
        self.denied()

    def test_checksum_and_bytes(self):
        self.seed()
        self.damage("a05_results", "UPDATE a05_results SET digest=?", ("0" * 64,))
        self.denied()
        self.damage("a05_results", "UPDATE a05_results SET payload=?,digest=?",
                    (b"broken", sha256(b"broken").hexdigest()))
        self.denied()

    def test_rehashed_damage(self):
        self.seed()
        raw, = self.case.rows("SELECT payload FROM a05_results")[0]
        for path, value in (
                (("package",), None), (("format_version",), 2), (("saved_version",), 5),
                (("saved_evidence_version",), 12), (("result", "execution_authorized"), True),
                (("result", "claim_id"), "CLM-003"), (("result", "run_id"), str(uuid4())),
                (("result", "result_id"), str(uuid4())), (("result", "attempt_id"), str(uuid4())),
                (("result", "invocation_id"), str(uuid4())), (("result", "task_id"), str(uuid4())),
                (("result", "parent_invocation_id"), str(uuid4())),
                (("result", "assembly_attempt_id"), str(uuid4())),
                (("result", "events", 0, "terminal"), str(uuid4())),
                (("package", "governance", "evidence_version"), 8),
                (("package", "governance", "stages", 0, "saved_version"), 3),
                (("package", "policy", "original", "page_number"), 2),
                (("package", "financial", "billed_cents"), 1),
                (("package", "authorization", "records", 0, "effective_end"), "2000-01-01"),
                (("sources", 0, 1), "0" * 64)):
            with self.subTest(path=path):
                data = json.loads(raw)
                item = data
                for key in path[:-1]:
                    item = item[key]
                item[path[-1]] = value
                altered = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode()
                self.damage("a05_results", "UPDATE a05_results SET payload=?,digest=?",
                            (altered, sha256(altered).hexdigest()))
                self.denied()

    def test_missing_terminal(self):
        self.seed()
        self.damage("trace_events", "DELETE FROM trace_events WHERE event_id=(SELECT terminal_event_id FROM a05_results)")
        self.denied()

    def test_foreign_terminal(self):
        self.seed()
        self.damage("trace_events", """UPDATE trace_events SET payload=json_set(payload,'$.output_ref',?)
                    WHERE event_id=(SELECT terminal_event_id FROM a05_results)""", (str(uuid4()),))
        self.denied()

    def test_incomplete_peer(self):
        self.seed()
        event = self.read().record.result.events[1].start
        self.damage("trace_events", "DELETE FROM trace_events WHERE event_id=?", (str(event),))
        self.denied()

    def test_missing_upstream_detail(self):
        self.seed()
        self.damage("a03_results", "DELETE FROM a03_results")
        self.denied()

    def test_missing_successor(self):
        self.seed()
        self.damage("snapshots", "DELETE FROM snapshots WHERE version=4")
        self.denied()

    def test_changed_evidence_snapshot(self):
        self.seed()
        self.damage("snapshots", "UPDATE snapshots SET payload=json_set(payload,'$.evidence_version',11) WHERE version=4")
        self.denied()

    def test_receipt_damage(self):
        self.seed()
        path = next(self.root.glob("t05-*-end.json"))
        data = json.loads(path.read_bytes())
        data["events"][1]["outcome"] = "invalid"
        path.write_text(json.dumps(data), encoding="utf-8")
        self.denied()

    def test_missing_receipt(self):
        self.seed()
        next(self.root.glob("t05-*-start.json")).unlink()
        self.denied()

    def test_removed_d28_review(self):
        self.seed(2, reviewed=True)
        self.damage("document_decisions", "DELETE FROM document_decisions")
        self.denied()

    def test_changed_attestation(self):
        self.seed(2, reviewed=True)
        self.damage("document_decisions", """UPDATE document_decisions
                    SET payload=json_set(payload,'$.attestation.accuracy_checked',json('false'))""")
        self.denied()

    def test_swapped_pair(self):
        self.seed()
        self.case.seed(3)
        other = self.case.run_case()
        raw, digest = self.case.rows("SELECT payload,digest FROM a05_results WHERE result_id=?",
                                     (str(other),))[0]
        self.damage("a05_results", "UPDATE a05_results SET payload=?,digest=? WHERE result_id=?",
                    (raw, digest, str(self.rid)))
        self.denied()

    def test_missing_checksum(self):
        self.seed()
        self.damage("a05_results", "ALTER TABLE a05_results DROP COLUMN digest")
        self.denied()

    def test_foreign_claim_locator(self):
        self.seed()
        event = self.read().record.result.events[1].terminal
        self.damage("trace_events", """UPDATE trace_events SET payload=json_set(payload,
                    '$.evidence[0].source_id','CLM-003') WHERE event_id=?""", (str(event),))
        self.denied()

    def test_interrupted_execution(self):
        self.case = capture.Runtime()
        self.addCleanup(self.case.doCleanups)
        self.case.setUp()
        self.case.seed()
        self.root = self.case.f.root
        with patch.object(runtime, "_commit", side_effect=SystemExit), self.assertRaises(SystemExit):
            self.case.run_case()
        self.rid = self.case.agents()[0].attempt_id
        self.denied()
        self.assertFalse(self.case.rows("SELECT * FROM a05_results"))

    def test_unsupported(self):
        from dataclasses import replace
        from backend.tools import evidence_package as tool

        original = tool.validate_recovery_option

        def unsupported(*args):
            return replace(original(*args), status="unsupported", reason="Unsupported option", validation=None)

        with patch.object(tool, "validate_recovery_option", unsupported):
            self.seed()
        self.assertEqual(self.read().record.result.disposition, "unsupported")
        self.history_only()

    def test_missing_evidence_pin(self):
        self.seed()
        self.damage("snapshots", "UPDATE snapshots SET payload=json_remove(payload,'$.evidence_version') WHERE version=3")
        self.denied()
