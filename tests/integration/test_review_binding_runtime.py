"""Synthetic confirmations in isolated WP07 stores. Never open the pilot case."""
import unittest
from unittest.mock import patch
from uuid import uuid4

from backend import document_reviews as reviews, investigations as states, traceability as trace
from backend.agents import a03, a03_runtime as a03rt, a04_runtime as runtime
from backend.agents.a03_binding import bind_review
from backend.contracts.a04 import Passage
from backend.contracts.common import EvidenceReference
from backend.tools.validation import ReviewedEvidence
from tests.integration import test_a04_runtime as base
from tests.unit.test_a03_binding import PAIR, SUB, PAY, TRAIN, WARN


class ReviewedRuntime(unittest.TestCase):
    def setUp(self):
        self.f = base.Custody()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()
        self.key = self.f.key

    def prepare(self, extra=None, **changes):
        f = self.f
        values = base.FIELDS | changes
        payer = f"Fictional payer {values['payer_id']} | Synthetic training document"
        row = ("{member_id} {plan_id} {authorization_id} {procedure_code} {facility_id} "
               "{effective_start_date} through {effective_end_date} (inclusive) APPROVED").format(**values)
        lines = [payer, row, PAIR, TRAIN, base.A + " | " + WARN]
        fields = [("payer_id",), ("intent", *(key for key in values if key != "payer_id")),
                  ("conditions", "limitations"), ("limitations",), ("limitations",)]
        conditions = (SUB,)
        if extra:
            lines.append(extra)
            fields.append(("conditions",))
            conditions += (extra,)
        f.texts[base.A] = "\n".join(lines)
        citations = tuple(Passage(fields=names, page=EvidenceReference(
            kind="page", source_id=base.A, source_version="1.0", page_number=1,
            origin="model_extracted", excerpt=line)) for line, names in zip(lines, fields, strict=True))
        d = base.finding(**values).model_copy(update=dict(passages=citations, conditions=conditions,
                                                        limitations=(PAY, TRAIN, WARN)))
        self.run4 = f.execute(base.candidate(d))
        self.req = f.request()
        self.record = f.confirm()

    def retrieve(self, run):
        return runtime.get_review_binding(self.key, version=run.saved_version,
                                          invocation_id=run.result.invocation_id, result_id=run.result_id)

    def supersede(self):
        with states._transaction(write=True) as db:
            db.execute("""INSERT INTO document_requests(request_id,result_id,investigation_id,version,payload)
                       VALUES (?,?,?,?,?)""", (str(uuid4()), str(uuid4()), str(self.key), 4, "{}"))

    def test_complete_round_trip(self):
        self.prepare()
        _, prepared = reviews.inspect_request(self.req.request_id)
        expected = bind_review(self.record, prepared, evidence_version=4)
        original = states.get_history(self.key)
        with patch.object(a03, "validate_authorization", wraps=a03.validate_authorization) as validator:
            run = self.f.revalidate()
        validator.assert_called_once_with("CLM-851", (self.f.fixture.review,))
        self.assertIs(type(validator.call_args.args[1][0]), ReviewedEvidence)
        self.assertEqual(run.saved_version, 5)
        self.assertEqual(run.result.sufficiency, "sufficient")
        self.assertEqual(run.result.review_binding, expected)
        states.initialize()
        self.assertEqual(self.f.fixture.read(run), run.result)
        self.assertEqual(self.retrieve(run), expected)
        self.assertEqual([x.value for x in expected.statements], [SUB, PAY, TRAIN, WARN])
        self.assertEqual([x.passage_indices for x in expected.statements], [(2,), (2,), (3,), (4,)])
        self.assertEqual(states.get_history(self.key)[:-1], original)
        self.assertEqual(reviews.history(self.key), (self.record,))
        self.assertEqual(runtime.get_execution(self.key, **self.f.ref, historical=True), self.run4)
        with self.assertRaises(reviews.StaleReview):
            reviews.current_decision(self.req.request_id)
        self.assertEqual(states.get_state(self.key).review_status, "none")
        self.assertIsNone(states.get_state(self.key).recommendation_version)
        agents = [e.agent_id for e in self.f.fixture.base.events() if e.kind == "agent" and e.status == "running"]
        self.assertEqual(agents, ["A02", "A03", "A04", "A03"])

    def test_unrestricted(self):
        self.f.execute()
        self.f.request()
        self.f.confirm()
        self.assertEqual(self.retrieve(self.f.revalidate()).statements, ())

    def test_initial_only(self):
        self.assertIsNone(self.f.fixture.read(self.f.prior).review_binding)
        with self.assertRaises(runtime.ClarificationRequired):
            self.retrieve(self.f.prior)

    def test_material(self):
        self.prepare("Requires referral.")
        with self.assertRaises(runtime.ClarificationRequired):
            self.f.revalidate()
        self.assertEqual(states.get_state(self.key).investigation_version, 4)

    def test_unknown(self):
        self.prepare("Refer to attachment.")
        with self.assertRaises(runtime.ClarificationRequired):
            self.f.revalidate()

    def test_omitted_terms_are_not_unrestricted(self):
        self.f.texts[base.A] += "\nOnly if referred."
        self.f.execute()
        self.f.request()
        self.f.confirm()
        with self.assertRaises(runtime.ClarificationRequired):
            self.f.revalidate()

    def test_unmapped_inline_qualifier(self):
        self.f.texts[base.A] += " only after referral"
        self.f.execute(base.candidate(base.finding(text=self.f.texts[base.A])))
        self.f.request()
        self.f.confirm()
        with self.assertRaises(runtime.ClarificationRequired):
            self.f.revalidate()

    def test_malformed_service_date(self):
        self.prepare()
        self.f.fixture.fixture("""UPDATE claims SET service_date='2026-02-30';
                                  UPDATE encounters SET service_date='2026-02-30';""")
        self.not_cleared()

    def test_expired(self):
        self.prepare(effective_start_date=base.date(2025, 1, 1), effective_end_date=base.date(2025, 12, 31))
        self.not_cleared()

    def test_identity(self):
        self.prepare(member_id="MEM-0999")
        self.not_cleared()

    def test_conflict(self):
        self.prepare(authorization_id="AUTH-888")
        self.not_cleared()

    def not_cleared(self):
        run = self.f.revalidate()
        self.assertNotEqual(run.result.sufficiency, "sufficient")
        self.assertEqual(len(self.f.fixture.read(run).review_binding.statements), 4)
        with self.assertRaises(runtime.ClarificationRequired):
            self.retrieve(run)

    def test_later_version(self):
        self.prepare()
        run = self.f.revalidate()
        current = states.get_state(self.key)
        states.save_state(self.key, current.model_copy(update={"investigation_version": 6}), expected_version=5)
        with self.assertRaises(states.VersionConflict):
            self.retrieve(run)

    def test_superseded_after_save(self):
        self.prepare()
        run = self.f.revalidate()
        self.supersede()
        with self.assertRaises(reviews.StaleReview):
            self.retrieve(run)

    def test_source_drift(self):
        self.prepare()
        run = self.f.revalidate()
        self.f.texts[base.A] += "\nCancelled"
        with self.assertRaises(runtime.ClarificationRequired):
            self.retrieve(run)

    def test_source_changed_during_assessment(self):
        self.prepare()
        real = a03rt.investigate_authorization

        def race(task):
            result = real(task)
            self.f.texts[base.A] += "\nNew qualifier"
            return result

        with patch.object(a03rt, "investigate_authorization", race), self.assertRaises(reviews.StaleReview):
            self.f.revalidate()
        self.assertEqual(states.get_state(self.key).investigation_version, 4)

    def test_agent_cannot_supply_binding(self):
        self.prepare()
        _, prepared = reviews.inspect_request(self.req.request_id)
        binding = bind_review(self.record, prepared, evidence_version=4)
        real = a03rt.investigate_authorization

        def inject(task):
            return real(task).model_copy(update={"review_binding": binding})

        with patch.object(a03rt, "investigate_authorization", inject), self.assertRaises(ValueError):
            self.f.revalidate()
        self.assertEqual(states.get_state(self.key).investigation_version, 4)

    def test_missing_tool_terminal(self):
        self.prepare()
        run = self.f.revalidate()
        timeline = trace.timeline

        def incomplete(*args, **kwargs):
            return tuple(e for e in timeline(*args, **kwargs) if not (
                e.task_id == run.result.task_id and e.tool_name == "extract_pdf_text" and e.status == "succeeded"))

        with patch.object(trace, "timeline", incomplete), self.assertRaises(trace.TraceFailure):
            self.retrieve(run)

    def test_superseded_during_validation(self):
        self.prepare()
        real = a03rt.investigate_authorization

        def race(task):
            result = real(task)
            self.supersede()
            return result

        with patch.object(a03rt, "investigate_authorization", race), self.assertRaises(reviews.StaleReview):
            self.f.revalidate()
        self.assertEqual(states.get_state(self.key).investigation_version, 4)

    def test_save_conflict(self):
        self.prepare()
        real = a03rt.investigate_authorization

        def race(task):
            result = real(task)
            state = states.get_state(self.key)
            states.save_state(self.key, state.model_copy(update={"investigation_version": 5}), expected_version=4)
            return result

        with patch.object(a03rt, "investigate_authorization", race), self.assertRaises(states.VersionConflict):
            self.f.revalidate()
        self.assertEqual(states.get_state(self.key).task_ids[-1], self.run4.result.task_id)

    def test_detail_rollback(self):
        self.prepare()
        with states._transaction(write=True) as db:
            db.execute("""CREATE TRIGGER fixture_failure BEFORE INSERT ON a03_results
                          BEGIN SELECT RAISE(ABORT,'fixture failure'); END""")
        with self.assertRaises(states.StorageError):
            self.f.revalidate()
        self.assertEqual(states.get_state(self.key).investigation_version, 4)
        self.assertEqual(reviews.current_decision(self.req.request_id), self.record)

    def test_missing_terminal(self):
        self.prepare()
        original = trace.append

        def fail(e):
            if e.kind == "agent" and e.status == "succeeded":
                raise trace.TraceFailure("fixture")
            return original(e)

        with patch.object(trace, "append", fail), self.assertRaises(a03rt.IncompleteTrace) as caught:
            self.f.revalidate()
        partial = caught.exception
        self.assertEqual(partial.saved_version, 5)
        with self.assertRaises(a03rt.IncompleteTrace):
            runtime.get_review_binding(self.key, version=5, invocation_id=partial.invocation_id,
                                       result_id=partial.result_id)

    def test_changed_binding(self):
        self.prepare()
        run = self.f.revalidate()
        # Substitute a damaged read without weakening store triggers.
        b = run.result.review_binding
        read = a03rt.get_result
        for change, error in ((None, runtime.ClarificationRequired),
                              (b.model_copy(update={"statements": b.statements[:-1]}), reviews.StaleReview),
                              (b.model_copy(update={"mapping_revision": "future"}), reviews.StaleReview),
                              (b.model_copy(update={"result_id": uuid4()}), reviews.StaleReview),
                              (b.model_copy(update={"request_id": uuid4()}), trace.TraceFailure)):
            altered = run.result.model_copy(update={"review_binding": change})

            def substitute(*args, **kwargs):
                return altered if kwargs["version"] == 5 else read(*args, **kwargs)

            with patch.object(a03rt, "get_result", substitute), self.assertRaises(error):
                self.retrieve(run)
