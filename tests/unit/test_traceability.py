"""Disposable runtime and miniature synthetic source. No actors are invoked."""
import sqlite3
import subprocess
import unittest
from contextlib import closing
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

from pydantic import ValidationError

from backend import investigations as inv, traceability as tr
from backend.contracts import EvidenceReference, InvestigationState, TraceEvent
from backend.tools import sources
from backend.tools.claims import get_claim
from backend.tools.structured import get_remittance
from backend.traceability import tools


class TraceTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(patch.object(inv, "_RUNTIME", root / "runtime"))
        self.enterContext(patch.object(sources, "_ROOT", root))
        self.db = root / "runtime/investigations.db"
        self.source = root / "data/sources/healthcare_sources.db"
        self.source.parent.mkdir(parents=True)
        with closing(sqlite3.connect(self.source)) as db:
            db.executescript("""
                CREATE TABLE claims(claim_id, encounter_id, member_id, payer_id,
                    procedure_code, service_date, facility_id, billed_amount_cents,
                    expected_payment_cents, authorization_reference, submission_date, claim_status);
                INSERT INTO claims VALUES ('CLM-871','ENC-8871','MEM-8871','PAY-882',
                    'X','2026-01-01','F',123,100,NULL,'2026-01-02','TEST');
                CREATE TABLE remittances(remittance_id,claim_id,payer_id,adjudication_date,
                    adjudication_status,denial_category,payer_message,paid_amount_cents,
                    patient_responsibility_cents);
                INSERT INTO remittances VALUES ('REM-871','CLM-871','PAY-882','2026-01-03',
                    'PAID',NULL,'sensitive message',100,0);
            """)
        inv.initialize()
        tr.initialize()
        self.a = self.create("CLM-871")
        self.b = self.create("CLM-872")

    def create(self, claim):
        return inv.create_investigation(InvestigationState(
            claim_id=claim, investigation_version=1, evidence_version=1,
            status="running", evidence_status="missing"))

    def start(self, meta=None, **fields):
        meta = meta or self.a
        data = dict(investigation_id=meta.investigation_id, run_id=meta.run_id,
                    task_id=uuid4(), attempt_id=uuid4(), invocation_id=uuid4(),
                    timestamp=datetime(2026, 1, 2, tzinfo=timezone(timedelta(hours=2))),
                    agent_id="A02", kind="runtime", status="running")
        return tr.Record(**{**data, **fields})

    def lookup(self, meta=None, name="get_claim", **fields):
        return self.start(meta, kind="tool", tool_name=name, **fields)

    def events(self, meta=None, **filters):
        m = meta or self.a
        return tr.timeline(m.investigation_id, m.run_id, **filters)

    def end(self, start, **fields):
        return start.model_copy(update={"event_id": uuid4(), "status": "succeeded", **fields})

    def test_parent_child_success(self):
        parent = self.start()
        tr.append(parent)
        child = self.lookup(parent_invocation_id=parent.invocation_id)
        result = tr.trace_tool(child)
        self.assertEqual(result, get_claim(self.a.claim_id))
        events = self.events(children_of=parent.invocation_id)
        self.assertEqual(events, self.events(invocation_id=child.invocation_id))
        self.assertEqual([e.status for e in events], ["running", "succeeded"])
        self.assertEqual(events[1].parent_task_id, parent.task_id)
        self.assertEqual(events[1].outcome, "ok")
        self.assertEqual(events[1].evidence[0].source_id, self.a.claim_id)
        self.assertGreaterEqual(events[1].duration_ms, 0)
        self.assertIsNone(events[0].duration_ms)
        self.assertIsInstance(events[0], TraceEvent)

    def test_remittance(self):
        result = tr.trace_tool(self.lookup(name="get_remittance"))
        self.assertEqual(result, get_remittance(self.a.claim_id))
        self.assertEqual(self.events()[-1].evidence[0].source_id, "REM-871")
        self.assertNotIn(b"sensitive message", self.db.read_bytes())

    def test_not_found_outcome(self):
        result = tr.trace_tool(self.lookup(self.b))
        self.assertEqual(result.status, "not_found")
        end = self.events(self.b)[-1]
        self.assertEqual((end.status, end.outcome, end.error_code), ("succeeded", "not_found", None))
        self.assertFalse(self.events())

    def test_technical_failure(self):
        self.source.unlink()
        result = tr.trace_tool(self.lookup())
        self.assertEqual(result.status, "technical_failure")
        event = self.events()[-1]
        self.assertEqual((event.status, event.error_code), ("failed", "technical_failure"))
        self.assertGreaterEqual(event.duration_ms, 0)

    def test_raised_failure_and_redaction(self):
        def broken(_):
            raise RuntimeError("sensitive exception text")
        with patch.dict(tools._LOOKUPS, get_claim=broken):
            with self.assertRaises(RuntimeError):
                tr.trace_tool(self.lookup())
        self.assertEqual(self.events()[-1].error_code, "tool_exception")
        self.assertNotIn(b"sensitive exception text", self.db.read_bytes())

    def test_page_redaction_and_refs(self):
        page = EvidenceReference(kind="page", source_id="DOC-888", source_version="1.0",
                                 page_number=1, excerpt="sensitive excerpt", origin="model_extracted")
        start = self.start(input_ref=str(uuid4()))
        end = self.end(start, evidence=(page,), output_ref=str(uuid4()))
        tr.append(start)
        tr.append(end)
        saved = self.events()[-1]
        self.assertEqual(saved.evidence[0].origin, "model_extracted")
        self.assertEqual(saved.evidence[0].excerpt, "[omitted]")
        self.assertEqual((saved.input_ref, saved.output_ref), (start.input_ref, end.output_ref))
        self.assertNotIn(b"sensitive excerpt", self.db.read_bytes())

    def test_order_restart_and_incomplete(self):
        events = [self.start() for _ in range(3)]
        seq = [tr.append(e) for e in events]
        self.assertEqual(seq, sorted(set(seq)))
        inv.initialize()
        tr.initialize()
        self.assertEqual(self.events(), tuple(events))
        self.assertEqual(self.events()[0].timestamp.utcoffset(), timedelta(0))
        self.assertEqual(len(inv.get_history(self.a.investigation_id)), 1)

    def test_retry_keeps_failure(self):
        start = self.start()
        tr.append(start)
        tr.append(self.end(start, status="failed", error_code="timeout"))
        retry = start.model_copy(update={"attempt_id": uuid4(), "event_id": uuid4()})
        tr.append(retry)
        tr.append(self.end(retry))
        self.assertEqual([e.status for e in self.events()],
                         ["running", "failed", "running", "succeeded"])

    def test_duplicates(self):
        start = self.start()
        tr.append(start)
        with self.assertRaises(tr.RejectedEvent):
            tr.append(start)
        with self.assertRaises(tr.RejectedEvent):
            tr.append(self.start(attempt_id=start.attempt_id))
        tr.append(self.end(start))
        with self.assertRaises(tr.RejectedEvent):
            tr.append(self.end(start))
        self.assertEqual(len(self.events()), 2)

    def test_correlation(self):
        start = self.start()
        tr.append(start)
        for bad in (self.start(run_id=self.b.run_id), self.start(investigation_id=uuid4()),
                    self.start(parent_invocation_id=uuid4()),
                    self.start(self.b, parent_invocation_id=start.invocation_id),
                    self.start(self.b, invocation_id=start.invocation_id),
                    self.start(self.b, task_id=start.task_id),
                    self.start(parent_invocation_id=start.invocation_id, parent_task_id=uuid4()),
                    self.end(start, attempt_id=uuid4())):
            with self.assertRaises(tr.RejectedEvent):
                tr.append(bad)
        with self.assertRaises(tr.RejectedEvent):
            self.events(self.b, invocation_id=start.invocation_id)
        with self.assertRaises(tr.RejectedEvent):
            tr.timeline(self.a.investigation_id, self.b.run_id)
        self.assertFalse(self.events(self.b))

    def test_invalid_metadata(self):
        start = self.start()
        for fields in (dict(input_ref="private"), dict(output_ref="raw"),
                       dict(status="unknown"), dict(duration_ms=-1),
                       dict(parent_invocation_id=start.invocation_id), dict(error_code="raw"),
                       dict(model_name="unexpected"), dict(timestamp=datetime(2026, 1, 1))):
            with self.assertRaises(ValidationError):
                tr.append(start.model_copy(update=fields))
        self.assertFalse(self.events())

    def test_foreign_references(self):
        ref = str(uuid4())
        tr.append(self.start(input_ref=ref))
        with self.assertRaises(tr.RejectedEvent):
            tr.append(self.start(self.b, input_ref=ref))
        claim = EvidenceReference(kind="row", source_version="1.0",
                                  source_id=self.a.claim_id, table="claims")
        with self.assertRaises(tr.RejectedEvent):
            tr.append(self.start(self.b, evidence=(claim,)))
        self.assertFalse(self.events(self.b))

    def test_bad_provenance_after_success(self):
        with closing(sqlite3.connect(self.source)) as db:
            db.execute("UPDATE remittances SET remittance_id='invalid'")
            db.commit()
        with self.assertRaises(tr.ToolTraceFailure) as caught:
            tr.trace_tool(self.lookup(name="get_remittance"))
        self.assertEqual(caught.exception.outcome, "ok")
        self.assertEqual([e.status for e in self.events()], ["running"])

    def test_model_metadata_fixture_only(self):
        start = self.start(kind="model", model_name="fixture")
        tr.append(start)
        tr.append(self.end(start, input_tokens=17, output_tokens=0))
        first, last = self.events()
        self.assertIsNone(first.input_tokens)
        self.assertEqual((last.input_tokens, last.output_tokens), (17, 0))
        self.assertIsNone(last.cost_usd_micros)

    def test_immutable(self):
        start = self.start()
        tr.append(start)
        with closing(sqlite3.connect(self.db)) as db:
            for sql in ("UPDATE trace_events SET sequence=5", "DELETE FROM trace_events"):
                with self.assertRaises(sqlite3.IntegrityError):
                    db.execute(sql)
        self.assertEqual(self.events(), (start,))

    def test_start_write_failure_prevents_call(self):
        with closing(sqlite3.connect(self.db)) as db:
            db.execute("DROP TABLE trace_events")
        with patch.dict(tools._LOOKUPS, get_claim=lambda _: self.fail("unexpected call")):
            with self.assertRaises(tr.TraceFailure):
                tr.trace_tool(self.lookup())

    def test_terminal_write_failure(self):
        with closing(sqlite3.connect(self.db)) as db:
            db.execute("""CREATE TRIGGER interrupt BEFORE INSERT ON trace_events
                        WHEN NEW.terminal=1 BEGIN SELECT RAISE(ABORT,'fixture'); END""")
        with self.assertRaises(tr.ToolTraceFailure) as caught:
            tr.trace_tool(self.lookup())
        self.assertEqual(caught.exception.outcome, "ok")
        self.assertEqual([e.status for e in self.events()], ["running"])

    def test_exclusion(self):
        for name in ("runtime/investigations.db", "runtime/investigations.db-journal"):
            subprocess.run(["git", "check-ignore", "-q", "--", name], check=True,
                           cwd=Path(__file__).resolve().parents[2])
