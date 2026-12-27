"""Disposable source and runtime. All interpretations and reviewer actions simulated."""
import unittest
from datetime import UTC, date, datetime
from hashlib import sha256
from unittest.mock import patch
from uuid import uuid4

from backend import investigations as states, traceability as trace, document_reviews as reviews
from backend.agents import a04_runtime as runtime, a04_grounding as grounding
from backend.agents.a04_model import Simulation, SimulatedReply, Limits
from backend.contracts.a04 import DocumentReviewDecision, DocumentInterpretation
from backend.tools import sources, documents
from tests.integration import test_a03_runtime as base
from tests.unit.test_a04_grounding import candidate, decision, A, B, page
from tests.unit.test_document_reviews import FULL

TEXT = "PrivateMarker APPROVED AUTH-851 MEM-0851 PAY-851 PLAN-851 MRI FAC-851 2026-01-01 2026-01-03"
FIELDS = dict(authorization_id="AUTH-851", member_id="MEM-0851", payer_id="PAY-851",
              plan_id="PLAN-851", procedure_code="MRI", facility_id="FAC-851",
              effective_start_date=date(2026, 1, 1), effective_end_date=date(2026, 1, 3))


def finding(key=A, text=TEXT, intent="approval", **changes):
    return decision(text, key=key, intent=intent, **(FIELDS | changes))


class Custody(unittest.TestCase):
    def setUp(self):
        self.fixture = base.AuthorizationRuntime()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.key = self.fixture.key
        self.texts = {A: TEXT}
        self.fixture.document().side_effect = lambda path, key, ref: documents.Extraction(
            "ok", (page(key, text=self.texts[key]),))
        self.enterContext(patch.dict(grounding._SHA256, dict.fromkeys((A, B), sha256(b"").hexdigest().upper())))
        runtime.initialize()
        self.a02 = self.fixture.base.execute()
        self.prior = self.fixture.execute(2, upstream=self.a02.result)
        self.args = dict(expected_version=3, a03_invocation_id=self.prior.result.invocation_id,
                         a03_result_id=self.prior.result_id)

    def execute(self, *items, replies=None, **changes):
        script = replies or tuple(SimulatedReply(i.model_dump_json(), {"cost_usd_micros": 7})
                                  for i in items or (candidate(finding()),))
        self.sim = Simulation(script, limits=Limits(calls=len(script), retries=1))
        self.run = runtime.run_a04(self.key, simulation=self.sim, **(self.args | changes))
        self.ref = dict(version=4, invocation_id=self.run.result.invocation_id)
        return self.run

    def request(self):
        self.req = runtime.request_review(self.key, **self.ref).request
        return self.req

    def confirm(self, action="confirm", corrections=(), partial=False):
        r = self.req
        pages = tuple(p.model_copy(update={"origin": "source"}) for p in r.candidate.evidence if p.kind == "page")
        review = DocumentReviewDecision(
            request=r, request_id=r.request_id, result_id=r.candidate.result_id,
            investigation_id=self.key, investigation_version=r.candidate.task.investigation_version,
            evidence_version=r.evidence_version,
            reviewer_id="simulated", timestamp=datetime.now(UTC), rationale="Synthetic fixture only",
            decision=action, verification_status="verified", corrections=corrections,
            reviewed_pages=pages[:1] if partial else pages)
        return reviews.record_decision(review, FULL)

    def revalidate(self):
        return runtime.revalidate_a03(self.key, expected_version=4, request_id=self.req.request_id)

    def test_reopening_and_history(self):
        run = self.execute()
        states.initialize()
        runtime.initialize()
        self.assertEqual(runtime.get_execution(self.key, **self.ref), run)
        self.assertEqual(run.attempts[0].reply.raw, self.sim.attempts[0].reply.raw)
        self.assertEqual(run.attempts[0].usage.cost_usd_micros, 7)
        self.assertEqual(self.request().candidate, run.result)
        self.confirm()
        new = self.revalidate()
        self.assertEqual(new.result.sufficiency, "sufficient")
        self.assertEqual(new.result.parent_invocation_id, run.result.invocation_id)
        self.assertEqual(self.fixture.base.events()[-1].input_ref, str(self.req.request_id))
        with self.assertRaises(ValueError):
            self.fixture.execute(5, reviewed=(self.fixture.review,))
        self.assertEqual(self.fixture.read(new), new.result)
        self.assertEqual(runtime.get_execution(self.key, **self.ref, historical=True), run)
        history = states.get_history(self.key)
        self.assertEqual(len(history), 5)
        for s in history[2:]:
            self.assertEqual(s.potential_exposure_cents, self.a02.result.potential_exposure_cents)
            self.assertTrue(set(self.prior.result.evidence) <= set(s.evidence))
        self.assertEqual(history[3].gaps, history[2].gaps)
        self.assertEqual(history[4].review_status, "none")
        with self.assertRaises(ValueError):
            self.revalidate()

    def test_nested(self):
        run = self.execute()
        events = self.fixture.base.events()
        children = [e for e in events if e.parent_invocation_id == run.result.invocation_id]
        self.assertEqual([e.kind for e in children], ["tool", "tool", "model", "model"])
        self.assertEqual(children[0].tool_name, "extract_pdf_text")
        self.assertEqual(children[-1].attempt_id, run.attempts[0].attempt_id)
        self.assertNotIn("PrivateMarker", str(events))
        self.assertNotIn("AUTH-851", str(events))
        self.assertEqual({e.agent_id for e in events}, {"A02", "A03", "A04"})

    def test_foreign_upstream(self):
        for name in ("a03_result_id", "a03_invocation_id"):
            with self.assertRaises(states.NotFound):
                self.execute(**{name: uuid4()})
            self.assertFalse(self.sim.attempts)

    def test_unrelated_document(self):
        self.assertEqual(self.execute(candidate(finding(B), key=B)).result.error_code, "wrong_document")
        self.assertEqual(states.get_state(self.key).investigation_version, 3)

    def test_failed_attempt(self):
        run = self.execute(replies=(SimulatedReply("{"),))
        self.assertEqual(run.result.error_code, "malformed_json")
        self.assertEqual(runtime.attempts(self.key, run.result.invocation_id)[0].reply.raw, "{")
        self.assertIsNone(run.saved_version)
        with self.assertRaises(ValueError):
            self.request()

    def test_retry(self):
        self.execute(replies=(SimulatedReply(error="timeout"), SimulatedReply(candidate(finding()).model_dump_json())))
        self.assertEqual([a.status for a in self.run.attempts], ["failed", "succeeded"])
        self.request()

    def test_incomplete_model_trace(self):
        real = trace.append

        def fail(event):
            if event.kind == "model" and event.status == "succeeded":
                raise trace.TraceFailure("fixture")
            return real(event)

        with patch.object(trace, "append", side_effect=fail):
            with self.assertRaises(trace.TraceFailure):
                self.execute()
        attempt, = self.sim.attempts
        self.assertEqual(runtime.attempts(self.key, attempt.request.invocation_id), (attempt,))
        self.assertEqual(states.get_state(self.key).investigation_version, 3)
        with self.assertRaises(trace.TraceFailure):
            self.execute()

    def test_integrity_failure(self):
        (sources._ROOT / "data/documents/DOC-001.pdf").write_bytes(b"changed fixture")
        run = self.execute()
        self.assertIsNone(run.saved_version)
        self.assertFalse(run.attempts)
        self.assertEqual(run.result.error_code, "preparation_failure")

    def test_stale_decision(self):
        self.execute()
        self.request()
        self.confirm()
        state = states.get_state(self.key)
        states.save_state(self.key, state.model_copy(update={"investigation_version": 5,
                          "evidence_version": 5}), expected_version=4)
        with self.assertRaises(reviews.StaleReview):
            reviews.current_decision(self.req.request_id)

    def test_pre_review(self):
        with self.assertRaisesRegex(ValueError, "persisted document review"):
            self.fixture.execute(3, reviewed=(self.fixture.review,))
        self.execute()
        self.request()
        with self.assertRaises(runtime.ClarificationRequired):
            self.revalidate()
        with self.assertRaises(ValueError):
            self.fixture.execute(4, reviewed=(self.fixture.review,))
        self.assertEqual(states.get_state(self.key).investigation_version, 4)

    def test_forged_candidate(self):
        result = self.execute().result
        with self.assertRaises(reviews.StaleReview):
            reviews.create_request(result.model_copy(update={"summary": "forged"}), evidence_version=4)
        self.request()
        with self.assertRaises(reviews.StaleReview):
            runtime.revalidate_a03(self.key, expected_version=4, request_id=uuid4())

    def test_stale_source(self):
        self.execute()
        self.request()
        self.confirm()
        self.texts[A] += " later cancellation"
        with self.assertRaises(reviews.StaleReview):
            self.revalidate()

    def test_restriction(self):
        self.texts[A] += " only weekdays"
        self.execute(candidate(finding(text=self.texts[A], limitations=("only weekdays",))))
        self.request()
        self.confirm()
        with self.assertRaises(runtime.ClarificationRequired):
            self.revalidate()

    def test_unresolved(self):
        cancel = decision(TEXT, intent="cancellation", authorization_id="AUTH-851")
        for item in (candidate(cancel),
                     candidate(finding(intent="ambiguous")), candidate(finding(), conflicts=("Disputed",)),
                     DocumentInterpretation(document_id=A, source_version="1.0", outcome="no_findings")):
            with self.subTest(item=item.outcome):
                other = Custody("test_nested")
                try:
                    other.setUp()
                    other.execute(item)
                    other.request()
                    with self.assertRaises(ValueError):
                        other.confirm()
                    with self.assertRaises(runtime.ClarificationRequired):
                        other.revalidate()
                finally:
                    other.doCleanups()

    def test_applicability(self):
        self.texts[A] = TEXT.replace("FAC-851", "FAC-899")
        self.execute(candidate(finding(text=self.texts[A], facility_id="FAC-899")))
        self.request()
        self.confirm()
        later = self.revalidate()
        self.assertNotEqual(later.result.sufficiency, "sufficient")
        self.assertEqual(later.saved_version, 5)

    def test_correction(self):
        self.texts[A] += " old AUTH-899"
        self.execute(candidate(finding(text=self.texts[A], authorization_id="AUTH-899")))
        self.request()
        d = finding(text=self.texts[A])
        p = d.passages[0]
        p = p.model_copy(update={"page": p.page.model_copy(update={"origin": "source"})})
        self.confirm("correct", (d.model_copy(update={"passages": (p,)}),))
        self.assertEqual(self.revalidate().result.sufficiency, "sufficient")
        self.assertEqual(reviews.history(self.key)[0].decision.request.candidate.interpretations[
            0].decisions[0].authorization_id, "AUTH-899")

    def test_state_rollback(self):
        with patch.object(runtime, "_insert", side_effect=states.StorageError("fixture")):
            with self.assertRaises(states.StorageError):
                self.execute()
        self.assertEqual(states.get_state(self.key).investigation_version, 3)
        self.assertEqual(len(runtime.attempts(self.key, self.sim.attempts[0].request.invocation_id)), 1)

    def test_stale_write(self):
        real = runtime.investigate_documents

        def race(*args, **kwargs):
            result = real(*args, **kwargs)
            state = states.get_state(self.key).model_copy(update={"investigation_version": 4})
            states.save_state(self.key, state, expected_version=3)
            return result

        with patch.object(runtime, "investigate_documents", side_effect=race):
            with self.assertRaises(states.VersionConflict):
                self.execute()
        self.assertEqual(states.get_state(self.key).task_ids[-1], self.prior.result.task_id)

    def test_terminal_failure(self):
        real = trace.append

        def fail(event):
            if event.kind == "agent" and event.status == "succeeded":
                raise trace.TraceFailure("fixture")
            return real(event)

        with patch.object(trace, "append", side_effect=fail):
            with self.assertRaises(trace.TraceFailure):
                self.execute()
        self.assertEqual(states.get_state(self.key).investigation_version, 4)
        with self.assertRaises(trace.TraceFailure):
            runtime.request_review(self.key, version=4, invocation_id=self.sim.attempts[0].request.invocation_id)

    def test_multiple(self):
        self.fixture.fixture("""INSERT INTO document_index VALUES ('DOC-002','PAYER_CORRESPONDENCE',
            'MEM-0851','PAY-851','Test','2026-01-01','unstructured/DOC-002.pdf','test')""")
        (sources._ROOT / "data/documents/DOC-002.pdf").touch()
        self.texts[B] = TEXT
        # Use a fresh store with both authorized documents indexed before A03.
        self.enterContext(patch.object(states, "_RUNTIME", sources._ROOT / "second"))
        states.initialize()
        trace.initialize()
        base.runtime.initialize()
        runtime.initialize()
        self.key = self.fixture.base.create("CLM-851").investigation_id
        prior = base.runtime.run_a03(self.key, claim_id="CLM-851", expected_version=1)
        self.args = dict(expected_version=2, a03_invocation_id=prior.result.invocation_id,
                         a03_result_id=prior.result_id)
        self.execute(candidate(finding()), candidate(finding(B), key=B))
        self.ref["version"] = 3
        self.request()
        with self.assertRaisesRegex(ValueError, "Complete reviewed coverage"):
            self.confirm(partial=True)
        self.confirm()
        later = runtime.revalidate_a03(self.key, expected_version=3, request_id=self.req.request_id)
        self.assertEqual({p.source_id for p in later.result.evidence if p.kind == "page"}, {A, B})


if __name__ == "__main__":
    for restricted in (False, True):
        f = Custody("test_nested")
        try:
            f.setUp()
            if restricted:
                f.texts[A] += " only weekdays"
            fields = {"conditions": ("only weekdays",)} if restricted else {}
            run = f.execute(candidate(finding(text=f.texts[A], **fields)))
            f.request()
            print("SIMULATED model and reviewer | pending", f.prior.result.pending_documents,
                  "| saved", run.saved_version, "| attempts", len(run.attempts),
                  "| original retained", runtime.get_execution(f.key, **f.ref).attempts == f.sim.attempts)
            with f.assertRaises(runtime.ClarificationRequired):
                f.revalidate()
            print("Before verification blocked | simulated decision", f.confirm().decision.verification_status)
            if restricted:
                with f.assertRaises(runtime.ClarificationRequired):
                    f.revalidate()
                print("Material condition blocked projection")
            else:
                print("Explicit A03", f.revalidate().result.sufficiency,
                      "| history", [s.investigation_version for s in states.get_history(f.key)])
        finally:
            f.doCleanups()
