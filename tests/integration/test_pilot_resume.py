"""Offline recovery only. All stores, approvals, credentials and HTTP replies are fixtures."""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
from threading import Barrier
from unittest import TestCase
from unittest.mock import patch
from uuid import UUID, uuid4

from backend import pilot, resume_pilot as resume, document_reviews as reviews
from backend.agents import a04_runtime, a04_openai as api
from tests.integration import test_pilot_preflight as fixtures


class ResumeTests(TestCase):
    def setUp(self):
        f = self.f = fixtures.CredentialTests()
        self.addCleanup(f.doCleanups)
        f.setUp()
        self.addCleanup(f.tearDown)
        self.enterContext(patch.object(resume, "os", pilot.os))
        self.enterContext(patch.object(resume.sys.stdin, "isatty", return_value=True))
        self.enterContext(patch("builtins.input", return_value="RESUME CLM-002 DOC-001"))
        self.folder = f.store / "reports"
        self.db = f.store / "investigations.db"
        self.key, self.prior = pilot._context()
        self.failed = a04_runtime.run_a04(
            self.key, expected_version=3, a03_invocation_id=self.prior.result.invocation_id,
            a03_result_id=self.prior.result_id, simulation=api.OpenAIPilot(mock_http=f.transport))
        self.assertEqual(self.failed.result.error_code, "missing_credentials")
        self.report = self.folder / pilot.REPORT
        self.report.write_bytes(b"synthetic original failure")
        self.enterContext(patch.object(resume, "_ORIGINAL", sha256(self.report.read_bytes()).hexdigest().upper()))
        self.pin()
        self.enterContext(patch.object(pilot, "_context", side_effect=AssertionError("replay")))
        self.enterContext(patch.object(resume, "_OWNER_GRANT", True))
        f.env[fixtures.NAME] = fixtures.MARKER

    def pin(self):
        # Only synthetic stores receive test pins. Never copy or open a retained case.
        self.enterContext(patch.object(resume, "_DATABASE", sha256(self.db.read_bytes()).hexdigest().upper()))

    def launch(self):
        return resume.main(["--resume-live"])

    def events(self):
        return pilot.traceability.timeline(self.key, self.prior.run_id)

    def original(self):
        with pilot.states._transaction() as db:
            return db.execute("SELECT * FROM a04_results WHERE invocation_id=?",
                              (str(self.failed.result.invocation_id),)).fetchone()

    def reject(self):
        before = self.f.files()
        self.assertNotEqual(self.launch(), 0)
        self.assertFalse(self.f.calls)
        self.assertTrue(before == self.f.files())

    def test_locked(self):
        with patch.object(resume, "_OWNER_GRANT", False):
            self.reject()
        self.assertEqual(resume.main([]), 2)

    def test_eligible_read_only(self):
        before = self.f.files()
        self.assertEqual(resume._eligible(), (self.key, self.prior))
        self.assertTrue(before == self.f.files())

    def test_resume(self):
        first, events, states = self.original(), self.events(), pilot.states.get_history(self.key)
        self.assertEqual(self.launch(), 0, self.f.output.getvalue())
        self.assertEqual(self.f.calls, [api.COUNT, api.CREATE])
        self.assertEqual(self.report.read_bytes(), b"synthetic original failure")
        self.assertEqual(self.original(), first)
        self.assertEqual(pilot.states.get_history(self.key)[:-1], states)
        self.assertEqual(self.events()[:len(events)], events)
        extra = self.events()[len(events):]
        self.assertEqual([e.agent_id for e in extra if e.kind == "agent"], ["A04", "A04"])
        self.assertNotEqual(extra[0].invocation_id, self.failed.result.invocation_id)
        self.assertEqual(extra[0].parent_invocation_id, self.prior.result.invocation_id)
        packet = json.loads((self.folder / resume.PACKET).read_text(encoding="utf-8"))
        self.assertEqual(packet["execution"]["result"]["verification_status"], "unverified")
        self.assertEqual(packet["execution"]["saved_version"], 4)
        self.assertEqual(reviews.history(self.key), ())
        with self.assertRaises(a04_runtime.ClarificationRequired):
            a04_runtime.revalidate_a03(self.key, expected_version=4,
                                       request_id=UUID(packet["review"]["request"]["request_id"]))
        with pilot.states._transaction() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM investigations WHERE claim_id='CLM-002'").fetchone(), (1,))
            self.assertEqual(db.execute("SELECT pilot,reserved_nanos FROM openai_pilot").fetchall(),
                             [("E2-live", 35_000_000)])
        self.assertFalse((self.folder / pilot.PACKET).exists())
        pilot._context.assert_not_called()

    def test_wrong_store(self):
        self.enterContext(patch.object(resume, "_DATABASE", "0" * 64))
        self.reject()

    def test_wrong_case(self):
        with pilot.states._transaction(write=True) as db:
            db.execute("UPDATE investigations SET claim_id='CLM-099' WHERE investigation_id=?", (str(self.key),))
        self.pin()
        self.reject()

    def test_wrong_lineage(self):
        original = resume.traceability.timeline

        def wrong(*args, **kwargs):
            events = original(*args, **kwargs)
            return tuple(e.model_copy(update={"parent_invocation_id": uuid4()})
                         if e.agent_id == "A04" and e.kind == "agent" else e for e in events)

        with patch.object(resume.traceability, "timeline", wrong):
            self.reject()

    def test_stale(self):
        state = pilot.states.get_state(self.key)
        pilot.states.save_state(self.key, state.model_copy(update={"investigation_version": 4}), expected_version=3)
        self.pin()
        self.reject()

    def test_document_scope(self):
        doc = next(e for e in self.prior.result.evidence if e.table == "document_index")
        extra = doc.model_copy(update={"source_id": "DOC-002"})
        prior = self.prior.result.model_copy(update={"pending_documents": ("DOC-001", "DOC-002")})
        with patch.object(a04_runtime, "_upstream", return_value=(prior, (doc, extra))):
            self.reject()

    def test_missing_trace(self):
        original = resume.traceability.timeline
        with patch.object(resume.traceability, "timeline",
                          side_effect=lambda *args, **kwargs: original(*args, **kwargs)[:-1]):
            self.reject()

    def test_prior_exchange(self):
        with pilot.states._transaction(write=True) as db:
            db.execute("INSERT INTO a04_attempts(attempt_id, investigation_id, invocation_id, payload) "
                       "VALUES (?,?,?,?)", (str(uuid4()), str(self.key), str(self.failed.result.invocation_id), "{}"))
        self.pin()
        self.reject()

    def test_reservation(self):
        self.assertTrue(api._reserve("live", uuid4()))
        self.pin()
        self.reject()

    def test_invalid_credential(self):
        self.f.env[fixtures.NAME] = "   "
        self.reject()
        self.assertIn("invalid_credential_format", self.f.output.getvalue())
        self.f.env.clear()
        self.reject()
        self.assertIn("missing_credentials", self.f.output.getvalue())

    def test_disappearing_credential(self):
        run = a04_runtime.run_a04

        def disappear(*args, **kwargs):
            self.f.env.clear()
            return run(*args, **kwargs)

        with patch.object(a04_runtime, "run_a04", disappear):
            self.assertEqual(self.launch(), 1)
        self.assertFalse(self.f.calls)
        self.assertIn("missing_credentials", (self.folder / resume.REPORT).read_text(encoding="utf-8"))
        with pilot.states._transaction() as db:
            self.assertIsNone(db.execute("SELECT 1 FROM sqlite_schema WHERE name='openai_pilot'").fetchone())

    def test_changed_original_report(self):
        self.report.write_bytes(b"different")
        self.reject()

    def test_timeout_and_reopen(self):
        def timeout(path, *args):
            self.f.calls.append(path)
            raise TimeoutError
        with patch.object(api, "_https", timeout):
            self.assertEqual(self.launch(), 1)
        self.assertEqual(self.f.calls, [api.COUNT])
        self.assertEqual(pilot.states.get_state(self.key).investigation_version, 3)
        pilot.states.initialize()
        self.assertFalse(api._reserve("live", uuid4()))
        self.assertEqual(self.launch(), 1)
        self.assertEqual(self.f.calls, [api.COUNT])
        self.assertFalse((self.folder / resume.PACKET).exists())

    def test_racing_launches(self):
        barrier = Barrier(2)
        record = pilot._record
        def race(*args):
            barrier.wait(timeout=10)
            return record(*args)
        with patch.object(pilot, "_record", race), ThreadPoolExecutor(max_workers=2) as pool:
            codes = list(pool.map(lambda _: self.launch(), range(2)))
        self.assertCountEqual(codes, [0, 1])
        self.assertEqual(self.f.calls, [api.COUNT, api.CREATE])

    def test_prior_review(self):
        with pilot.states._transaction(write=True) as db:
            db.execute("INSERT INTO document_requests(request_id,result_id,investigation_id,version,payload) "
                       "VALUES (?,?,?,?,?)", (str(uuid4()), str(uuid4()), str(self.key), 3, "{}"))
        self.pin()
        self.reject()

    def test_report_conflict(self):
        (self.folder / resume.REPORT).write_bytes(b"existing")
        self.reject()
