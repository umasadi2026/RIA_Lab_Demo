"""Explicit A03 invocations against disposable WP05 fixtures with synthetic authorizations."""
import json
import unittest
from unittest.mock import patch
from uuid import uuid4

from backend import investigations as inv, traceability as tr
from backend.agents import a03_runtime as runtime
from backend.tools import documents, sources
from backend.tools.validation import ReviewedEvidence
from backend.traceability import tools
from tests.integration import test_a02_runtime as fixtures


class AuthorizationRuntime(unittest.TestCase):
    def setUp(self):
        base = fixtures.RuntimeTests()
        self.addCleanup(base.doCleanups)
        base.setUp()
        self.base = base
        self.key, self.run_id = base.key, base.run_id
        self.fixture = base.fixture
        self.fixture("""
            CREATE TABLE authorizations(auth_record_id, authorization_id, member_id, payer_id,
                plan_id, procedure_code, facility_id, effective_start_date, effective_end_date,
                authorization_status, record_timestamp);
            INSERT INTO authorizations VALUES ('AR-851','AUTH-851','MEM-0851','PAY-851',
                'PLAN-851','MRI','FAC-851','2026-01-01','2026-01-03','APPROVED','T');
            CREATE TABLE document_index(document_id, document_type, member_id, payer_id,
                document_title, received_date, file_path, source_system);
        """)
        registry = sources._ROOT / "data/registries/business_rules.json"
        payload = json.loads(registry.read_text(encoding="utf-8"))
        payload["rules"].extend(dict(id=k, name=k, condition="fixture", action="fixture")
                                for k in ("BR04", "BR05", "BR06"))
        registry.write_text(json.dumps(payload), encoding="utf-8")
        self.review = ReviewedEvidence("DOC-001", 1, "AUTH-851", "MEM-0851", "PAY-851",
                                       "PLAN-851", "MRI", "FAC-851", "2026-01-01",
                                       "2026-01-03", "APPROVED")
        runtime.initialize()

    def document(self):
        self.fixture("""INSERT INTO document_index VALUES ('DOC-001','PAYER_CORRESPONDENCE',
            'MEM-0851','PAY-851','Test','2026-01-01','unstructured/DOC-001.pdf','test')""")
        pdf = sources._ROOT / "data/documents/DOC-001.pdf"
        pdf.parent.mkdir()
        pdf.touch()
        text = "PrivateMarker " + " ".join(str(x) for x in vars(self.review).values())
        return self.enterContext(patch.object(documents, "_extract", return_value=documents.Extraction(
            "ok", (documents.Page("DOC-001", "fixture", 1, text),))))

    def execute(self, version=1, **kwargs):
        return runtime.run_a03(self.key, claim_id="CLM-851", expected_version=version, **kwargs)

    def read(self, execution, **changes):
        args = dict(version=execution.saved_version, invocation_id=execution.result.invocation_id,
                    result_id=execution.result_id)
        return runtime.get_result(self.key, **(args | changes))

    def events(self):
        return [e for e in self.base.events() if e.agent_id == "A03"]

    def test_upstream_and_reopening(self):
        a02 = self.base.execute()
        previous = inv.get_state(self.key)
        execution = self.execute(2, upstream=a02.result)
        self.assertEqual(execution.run_id, a02.run_id)
        self.assertEqual(execution.result.parent_invocation_id, a02.result.invocation_id)
        self.assertEqual(self.events()[0].parent_task_id, a02.result.task_id)
        self.assertEqual(execution.saved_version, 3)
        inv.initialize()
        tr.initialize()
        runtime.initialize()
        self.assertEqual(self.read(execution), execution.result)
        self.assertEqual(inv.get_state(self.key, 2), previous)
        current = inv.get_state(self.key)
        self.assertEqual(current.task_ids, previous.task_ids + (execution.result.task_id,))
        self.assertTrue(set(previous.evidence) <= set(current.evidence))
        for field in ("expected_payment_cents", "paid_amount_cents", "potential_exposure_cents"):
            self.assertEqual(getattr(previous, field), getattr(current, field))

    def test_nested_calls(self):
        execution = self.execute()
        self.assertEqual(execution.result.suggested_next_step, "A05")
        events = self.base.events()
        self.assertEqual(len(events), 16)
        self.assertEqual(events[-1].assessment, "sufficient")
        self.assertEqual(events[-1].output_ref, str(execution.result_id))
        self.assertEqual({e.agent_id for e in events}, {"A03"})
        starts = [e for e in events if e.status == "running"]
        self.assertEqual([e.tool_name for e in starts], [
            None, "validate_authorization", "get_claim", "get_encounter", "get_patient",
            "get_authorization", "find_documents", "get_payer_rules"])
        for e in starts:
            first, end = [x for x in events if x.invocation_id == e.invocation_id]
            self.assertEqual(first.attempt_id, end.attempt_id)
            self.assertEqual(end.status, "succeeded")
            self.assertGreaterEqual(end.duration_ms, 0)
            self.assertEqual(end.task_id, execution.result.task_id)
            self.assertEqual(end.run_id, self.run_id)
            if e.tool_name:
                parent = starts[0] if e.tool_name in ("validate_authorization", "get_payer_rules") else starts[1]
                self.assertEqual(e.parent_invocation_id, parent.invocation_id)
        self.assertNotIn("PrivateMarker", str(events))

    def test_explicit_revalidation(self):
        reader = self.document()
        initial = self.execute()
        reader.assert_not_called()
        self.assertEqual(initial.result.suggested_next_step, "A04")
        self.assertEqual(inv.get_state(self.key).status, "blocked")
        later = self.execute(2, reviewed=(self.review,))
        self.assertEqual(later.result.parent_invocation_id, initial.result.invocation_id)
        self.assertEqual(later.result.sufficiency, "sufficient")
        self.assertEqual(self.read(later), later.result)
        self.assertTrue(inv.get_state(self.key, 2).gaps)
        self.assertFalse(inv.get_state(self.key).gaps)
        with self.assertRaises(inv.VersionConflict):
            self.read(initial)
        self.assertEqual(self.read(initial, historical=True), initial.result)
        self.assertEqual([e.outcome for e in self.events() if e.tool_name == "extract_pdf_text"],
                         [None, "ok"])
        self.assertNotIn("PrivateMarker", str(self.events()))
        self.assertNotIn("AUTH-851", str(self.events()))
        self.assertIn("AUTH-851", [e.excerpt for e in self.read(later).evidence])

    def test_conflict(self):
        self.fixture("""INSERT INTO authorizations SELECT 'AR-852',authorization_id,member_id,
            payer_id,plan_id,procedure_code,facility_id,effective_start_date,effective_end_date,
            'CANCELLED','T' FROM authorizations""")
        result = self.read(self.execute())
        self.assertEqual(result.sufficiency, "conflicting")
        self.assertEqual(result.conflicts, inv.get_state(self.key).conflicts)
        self.assertEqual(self.events()[-1].assessment, "conflicting")

    def test_extraction_failure(self):
        reader = self.document()
        reader.return_value = documents.Extraction("technical_failure", error="PrivateMarker")
        run = self.execute(reviewed=(self.review,))
        self.assertEqual(run.result.error_code, "extraction_failed")
        self.assertEqual(run.result.suggested_next_step, "controlled_error")
        self.assertIsNone(run.saved_version)
        self.assertEqual(self.events()[-1].status, "failed")
        self.assertNotIn("PrivateMarker", str(self.events()))

    def test_unsupported_page(self):
        reader = self.document()
        reader.return_value = documents.Extraction("ok", (documents.Page("DOC-001", "x", 1, "OTHER"),))
        run = self.execute(reviewed=(self.review,))
        self.assertEqual(self.read(run).sufficiency, "incomplete")
        self.assertEqual(run.saved_version, 2)

    def test_source_failure(self):
        self.fixture("DROP TABLE authorizations")
        run = self.execute()
        self.assertEqual(run.result.status, "failed")
        self.assertIsNone(run.result_id)
        self.assertEqual(inv.get_history(self.key), (self.base.initial,))
        self.assertEqual([e.outcome for e in self.events() if e.tool_name == "validate_authorization"],
                         [None, "technical_failure"])

    def test_wrong_inputs(self):
        with self.assertRaises(inv.VersionConflict):
            self.execute(2)
        with self.assertRaises(ValueError):
            runtime.run_a03(self.key, claim_id="CLM-852", expected_version=1)
        with self.assertRaises(inv.NotFound):
            runtime.run_a03(uuid4(), claim_id="CLM-851", expected_version=1)
        inv.save_state(self.key, self.base.initial.model_copy(update=dict(
            investigation_version=2, status="cancelled")), expected_version=1)
        with self.assertRaises(ValueError):
            self.execute(2)
        self.assertFalse(self.events())

    def test_wrong_upstream(self):
        prior = self.base.execute().result
        for change in (dict(invocation_id=uuid4()), dict(investigation_id=uuid4()),
                       dict(task_id=uuid4()), dict(paid_amount_cents=999)):
            with self.assertRaises(ValueError):
                self.execute(2, upstream=prior.model_copy(update=change))
        with self.assertRaises(ValueError):
            self.execute(2)
        self.assertFalse(self.events())

    def test_wrong_detail(self):
        run = self.execute()
        for change in (dict(invocation_id=uuid4()), dict(result_id=uuid4())):
            with self.assertRaises(inv.NotFound):
                self.read(run, **change)
        other = self.base.create("CLM-852")
        with self.assertRaises(inv.NotFound):
            runtime.get_result(other.investigation_id, version=1, invocation_id=run.result.invocation_id,
                               result_id=run.result_id)

    def test_result_correlation(self):
        original = runtime.investigate_authorization
        with patch.object(runtime, "investigate_authorization",
                          lambda t: original(t).model_copy(update={"invocation_id": uuid4()})):
            with self.assertRaises(ValueError):
                self.execute()
        self.assertEqual(inv.get_history(self.key), (self.base.initial,))
        self.assertEqual(self.events()[-1].status, "failed")

    def test_state_failure(self):
        with patch.object(inv, "_append", side_effect=inv.StorageError), self.assertRaises(inv.StorageError):
            self.execute()
        self.assertEqual(inv.get_history(self.key), (self.base.initial,))
        self.assertEqual(self.events()[-1].status, "failed")

    def test_concurrent_state_change(self):
        original = runtime.investigate_authorization

        def race(task):
            inv.save_state(self.key, self.base.initial.model_copy(update={"investigation_version": 2}),
                           expected_version=1)
            return original(task)

        with patch.object(runtime, "investigate_authorization", race), self.assertRaises(inv.VersionConflict):
            self.execute()
        self.assertEqual(inv.get_state(self.key).task_ids, ())
        self.assertIsNone(self.events()[-1].output_ref)
        self.assertEqual(self.events()[-1].status, "failed")

    def test_detail_failure_rolls_back_state(self):
        with inv._transaction(write=True) as db:
            db.execute("""CREATE TRIGGER reject_detail BEFORE INSERT ON a03_results
                          BEGIN SELECT RAISE(ABORT, 'fixture'); END""")
        with self.assertRaises(inv.StorageError):
            self.execute()
        self.assertEqual(inv.get_history(self.key), (self.base.initial,))
        self.assertEqual(self.events()[-1].status, "failed")
        self.assertIsNone(self.events()[-1].output_ref)

    def test_terminal_failure(self):
        append = tr.append

        def fail(event):
            if event.status != "running":
                raise tr.TraceFailure()
            return append(event)

        with patch.object(tr, "append", fail), self.assertRaises(runtime.IncompleteTrace) as caught:
            self.execute()
        partial = caught.exception
        self.assertEqual(partial.saved_version, 2)
        with self.assertRaises(runtime.IncompleteTrace):
            runtime.get_result(self.key, version=2, invocation_id=partial.invocation_id,
                               result_id=partial.result_id)
        with self.assertRaises(tr.TraceFailure):
            self.execute(2, reviewed=(self.review,))

    def test_nested_trace_failure(self):
        append = tools.append

        def fail(event):
            if event.tool_name == "get_patient" and event.status != "running":
                raise tr.TraceFailure()
            return append(event)

        with patch.object(tools, "append", fail), self.assertRaises(tr.ToolTraceFailure):
            self.execute()
        self.assertEqual(inv.get_history(self.key), (self.base.initial,))
        self.assertEqual(self.events()[-1].status, "failed")


if __name__ == "__main__":
    case = AuthorizationRuntime()
    try:
        case.setUp()
        case.document()
        upstream = case.base.execute()
        print("Existing", case.key, "run", case.run_id, "A02 version", upstream.saved_version)
        execution = case.execute(2, upstream=upstream.result)
        result = execution.result
        print("A03", result.invocation_id, result.status, result.sufficiency, result.suggested_next_step)
        print("Evidence", *(e.source_id for e in result.evidence))
        print("Saved version", execution.saved_version, "result", execution.result_id)
        for event in case.events():
            if event.status != "running":
                print(event.tool_name or event.agent_id, event.outcome or event.assessment,
                      event.duration_ms, "ms", str(event.invocation_id)[:8],
                      "parent", str(event.parent_invocation_id)[:8])
        inv.initialize()
        tr.initialize()
        runtime.initialize()
        print("Reopened identical", case.read(execution) == result)
    finally:
        case.doCleanups()
