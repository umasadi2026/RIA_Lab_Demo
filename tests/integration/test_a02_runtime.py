"""Standalone A02 with real tools and disposable synthetic sources and runtime."""
import json
import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

from backend import investigations as inv, traceability as tr
from backend.agents import a02_runtime as runtime
from backend.contracts import InvestigationState
from backend.tools import sources
from backend.traceability import tools


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(patch.object(inv, "_RUNTIME", root / "runtime"))
        self.enterContext(patch.object(sources, "_ROOT", root))
        self.source = root / "data/sources/healthcare_sources.db"
        self.source.parent.mkdir(parents=True)
        self.fixture("""
            CREATE TABLE claims(claim_id, encounter_id, member_id, payer_id, procedure_code,
                service_date, facility_id, billed_amount_cents, expected_payment_cents,
                authorization_reference, submission_date, claim_status);
            INSERT INTO claims VALUES ('CLM-851','ENC-0851','MEM-0851','PAY-851','MRI',
                '2026-01-01','FAC-851',95000,80000,NULL,'2026-01-02','SUBMITTED');
            CREATE TABLE patients(patient_id,first_name,last_name,date_of_birth,member_id,
                payer_id,plan_id);
            INSERT INTO patients VALUES ('PAT-851','PrivateMarker','Test','1990-01-01',
                'MEM-0851','PAY-851','PLAN-851');
            CREATE TABLE encounters(encounter_id,patient_id,encounter_type,service_date,
                procedure_code,procedure_description,provider_id,facility_id,department,
                encounter_status);
            INSERT INTO encounters VALUES ('ENC-0851','PAT-851','OP','2026-01-01','MRI',
                'Scan','PRV-851','FAC-851','D','DONE');
            CREATE TABLE remittances(remittance_id,claim_id,payer_id,adjudication_date,
                adjudication_status,denial_category,payer_message,paid_amount_cents,
                patient_responsibility_cents);
            INSERT INTO remittances VALUES ('REM-851','CLM-851','PAY-851','2026-01-03',
                'DENIED','AUTHORIZATION','PrivateMarker',101,0);
        """)
        registry = root / "data/registries/business_rules.json"
        registry.parent.mkdir()
        registry.write_text(json.dumps({"version": "1.0", "rules": [
            dict(id=k, name=k, condition=v, action="fixture") for k, v in {
                "BR01": "adjudication_status=DENIED and denial_category=AUTHORIZATION",
                "BR02": "max(0, expected_payment_cents - paid_amount_cents) >= 50000",
                "BR08": "missing"}.items()]}), encoding="utf-8")
        inv.initialize()
        tr.initialize()
        self.initial = self.create("CLM-851")
        self.key = self.initial.investigation_id
        self.run_id = inv.get_investigation(self.key).run_id

    def fixture(self, sql):
        with closing(sqlite3.connect(self.source)) as db:
            db.executescript(sql)

    def create(self, claim):
        state = InvestigationState(investigation_version=1, evidence_version=1,
                                   status="pending", claim_id=claim, evidence_status="missing")
        inv.create_investigation(state)
        return state

    def execute(self):
        return runtime.run_a02(self.key, expected_version=1)

    def events(self):
        return tr.timeline(self.key, self.run_id)

    def test_correlated_trace(self):
        execution = self.execute()
        result = execution.result
        self.assertEqual(result.suggested_next_step, "investigate_authorization")
        self.assertEqual(execution.run_id, self.run_id)
        inv.initialize()
        tr.initialize()
        events = self.events()
        self.assertEqual([e.kind for e in events if e.kind != "tool"], ["agent", "agent"])
        self.assertEqual([events[0].status, events[-1].status], ["running", "succeeded"])
        self.assertEqual(events[-1].evidence, result.evidence)
        self.assertEqual(events[0].invocation_id, result.invocation_id)
        for event in events:
            self.assertEqual((event.investigation_id, event.run_id, event.agent_id, event.task_id),
                             (self.key, execution.run_id, "A02", result.task_id))
            self.assertNotIn("PrivateMarker", event.model_dump_json())
        children = tr.timeline(self.key, self.run_id, children_of=result.invocation_id)
        self.assertEqual(children, events[1:-1])
        starts = [e for e in children if e.status == "running"]
        self.assertEqual([e.tool_name for e in starts], [
            "get_claim", "get_patient", "get_encounter", "get_remittance", "calculate_exposure",
            "get_denial_definition", "get_payer_rules", "get_payer_rules"])
        self.assertEqual(len(children), 16)
        self.assertEqual(len({e.invocation_id for e in starts}), 8)
        for start, key in zip(starts, ["CLM-851", "PAT-851", "ENC-0851", "REM-851",
                                       None, "BR01", "BR01", "BR02"], strict=True):
            first, last = [e for e in children if e.invocation_id == start.invocation_id]
            self.assertEqual(first.attempt_id, last.attempt_id)
            self.assertEqual((last.status, last.outcome), ("succeeded", "ok"))
            self.assertGreaterEqual(last.duration_ms, 0)
            self.assertEqual([e.source_id for e in last.evidence], [key] if key else [])

    def test_persisted_history(self):
        other = self.create("CLM-852")
        execution = self.execute()
        before, after = inv.get_history(self.key)
        self.assertEqual(before, self.initial)
        self.assertEqual((execution.saved_version, after.investigation_version), (2, 2))
        self.assertEqual(after.task_ids, (execution.result.task_id,))
        self.assertEqual(after.evidence, execution.result.evidence)
        self.assertEqual(after.potential_exposure_cents, 79899)
        self.assertEqual(inv.get_history(other.investigation_id), (other,))
        meta = inv.get_investigation(other.investigation_id)
        self.assertEqual(tr.timeline(meta.investigation_id, meta.run_id), ())

    def test_not_found(self):
        self.fixture("DELETE FROM claims")
        execution = self.execute()
        self.assertEqual(execution.result.business_outcome, "claim_not_found")
        self.assertEqual([e.status for e in self.events()], ["running", "running",
                                                            "succeeded", "succeeded"])
        self.assertEqual(self.events()[2].outcome, "not_found")
        self.assertEqual(inv.get_state(self.key).evidence_status, "missing")

    def test_failure(self):
        self.fixture("DROP TABLE claims")
        execution = self.execute()
        self.assertIsNone(execution.saved_version)
        self.assertEqual(execution.result.status, "failed")
        self.assertEqual(self.events()[2].error_code, "technical_failure")
        self.assertEqual(self.events()[-1].status, "failed")
        self.assertEqual(inv.get_history(self.key), (self.initial,))

    def test_unresolved(self):
        self.fixture("UPDATE remittances SET denial_category='OTHER', paid_amount_cents=NULL")
        result = self.execute().result
        self.assertEqual(result.business_outcome, "undetermined")
        self.assertEqual(inv.get_state(self.key).status, "blocked")
        self.assertIsNone(inv.get_state(self.key).potential_exposure_cents)
        self.assertEqual([e.outcome for e in self.events() if e.outcome and e.outcome != "ok"],
                         ["missing_input", "unsupported"])
        self.assertEqual(self.events()[-1].status, "succeeded")

    def test_stale_writer(self):
        save = inv.save_state

        def race(*args, **kwargs):
            save(self.key, self.initial.model_copy(update={"investigation_version": 2}),
                 expected_version=1)
            return save(*args, **kwargs)

        with patch.object(inv, "save_state", race), self.assertRaises(inv.VersionConflict):
            self.execute()
        self.assertEqual(inv.get_state(self.key).task_ids, ())
        self.assertEqual(self.events()[-1].status, "failed")
        events = self.events()
        with self.assertRaises(inv.VersionConflict):
            self.execute()
        self.assertEqual(self.events(), events)

    def test_write_failure(self):
        with patch.object(inv, "save_state", side_effect=inv.StorageError), self.assertRaises(inv.StorageError):
            self.execute()
        self.assertEqual(self.events()[-1].status, "failed")
        self.assertEqual(inv.get_history(self.key), (self.initial,))

    def test_refresh_cannot_discard_prior_sources(self):
        self.execute()
        history = inv.get_history(self.key)
        self.fixture("DELETE FROM remittances")
        with self.assertRaises(ValueError):
            runtime.run_a02(self.key, expected_version=2)
        self.assertEqual(inv.get_history(self.key), history)
        self.assertEqual(self.events()[-1].status, "failed")

    def test_tool_exception_is_bounded(self):
        with patch("backend.tools.claims._claim_row", side_effect=OSError("PrivateMarker")):
            self.assertEqual(self.execute().result.status, "failed")
        self.assertEqual(self.events()[2].error_code, "technical_failure")
        with patch("backend.tools.claims._claim_row", side_effect=RuntimeError("PrivateMarker")):
            with self.assertRaises(RuntimeError):
                self.execute()
        self.assertEqual(self.events()[-2].error_code, "tool_exception")
        self.assertEqual(self.events()[-1].status, "failed")
        self.assertNotIn("PrivateMarker", str(self.events()))

    def test_terminal_failure_after_commit(self):
        append = tr.append

        def interrupt(event):
            if event.status != "running":
                raise tr.TraceFailure()
            return append(event)

        with patch.object(tr, "append", interrupt), self.assertRaises(runtime.TerminalFailure) as caught:
            self.execute()
        self.assertEqual(caught.exception.saved_version, 2)
        self.assertEqual(inv.get_state(self.key).investigation_version, 2)
        self.assertEqual(len(self.events()), 17)

    def test_tool_terminal_failure(self):
        append = tools.append

        def interrupt(event):
            if event.status != "running":
                raise tr.TraceFailure()
            return append(event)

        with patch.object(tools, "append", interrupt), self.assertRaises(tr.ToolTraceFailure):
            self.execute()
        self.assertEqual([e.status for e in self.events()], ["running", "running", "failed"])
        self.assertEqual(inv.get_history(self.key), (self.initial,))

    def test_wrong_task(self):
        original = runtime.investigate_claim
        with patch.object(runtime, "investigate_claim",
                          lambda t: original(t).model_copy(update={"task_id": uuid4()})):
            with self.assertRaises(ValueError):
                self.execute()
        self.assertEqual(inv.get_history(self.key), (self.initial,))
        self.assertEqual(self.events()[-1].status, "failed")


if __name__ == "__main__":
    case = RuntimeTests()
    try:
        case.setUp()
        execution = case.execute()
        result = execution.result
        print("A02", result.status, result.business_outcome)
        print("Investigation", case.key, "run", execution.run_id)
        print("Task", result.task_id, "invocation", result.invocation_id)
        for event in tr.timeline(case.key, case.run_id, children_of=result.invocation_id):
            if event.outcome:
                print(event.tool_name, event.outcome, event.duration_ms, "ms",
                      *(ref.source_id for ref in event.evidence))
        for state in inv.get_history(case.key):
            print("Version", state.investigation_version, state.evidence_status,
                  "potential exposure (cents)", state.potential_exposure_cents)
    finally:
        case.doCleanups()
