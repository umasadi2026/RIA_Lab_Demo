"""Exercise environment selection with synthetic inputs and no network or retained store."""
import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from hashlib import sha256
from types import SimpleNamespace
from unittest.mock import patch

from backend import pilot
from backend.agents import a04_openai as api, a04_grounding as grounding
from backend.tools import documents
from tests.integration import test_a03_runtime as fixtures
from tests.integration.test_a04_openai import envelope
from tests.integration.test_a04_runtime import TEXT
from tests.unit.test_a04_grounding import A, page, task

MARKER = "offlineOnlyMarker749"
NAME = "OPENAI_API_KEY"


class CredentialTests(unittest.TestCase):
    def setUp(self):
        self.env = {}
        for module in (pilot, api):
            self.enterContext(patch.object(module, "os", SimpleNamespace(environ=self.env)))
        self.network = self.enterContext(patch.object(api.http.client, "HTTPSConnection",
                                                      side_effect=AssertionError("network blocked")))
        self.enterContext(patch.object(api, "_https", self.transport))
        self.calls = []
        self.status = 200
        self.output = io.StringIO()
        self.enterContext(redirect_stdout(self.output))
        self.enterContext(redirect_stderr(self.output))
        base = fixtures.AuthorizationRuntime()
        self.addCleanup(base.doCleanups)
        base.setUp()
        base.fixture("""UPDATE claims SET claim_id='CLM-002';
                        UPDATE remittances SET claim_id='CLM-002';""")
        base.document().return_value = documents.Extraction("ok", (page(text=TEXT),))
        self.enterContext(patch.dict(grounding._SHA256, {A: sha256(b"").hexdigest().upper()}))
        self.store = pilot.states._RUNTIME
        (self.store / "reports").mkdir()
        self.enterContext(patch.object(pilot, "ROOT", self.store.parent))
        self.enterContext(patch.object(pilot, "_integrity"))
        self.enterContext(patch("builtins.input", return_value="RUN CLM-002 DOC-001"))

    def transport(self, path, body, key, correlation):
        self.assertTrue(key == MARKER)
        self.calls.append(path)
        if self.status != 200:
            return self.status, b"{}"
        if path == api.COUNT:
            return 200, b'{"object":"response.input_tokens","input_tokens":2000}'
        return 200, json.dumps(envelope()).encode()

    def files(self):
        return {p: p.read_bytes() for p in self.store.rglob("*") if p.is_file()}

    def tearDown(self):
        self.network.assert_not_called()
        self.assertFalse(api._LIVE_APPROVED)
        self.assertFalse(MARKER in self.output.getvalue())
        for data in self.files().values():
            self.assertFalse(MARKER.encode() in data)

    def test_absent_and_unusable(self):
        prepared = grounding.prepare_documents(task(A).model_copy(update={"claim_id": "CLM-002"}))
        adapter = api.OpenAIPilot()
        request = adapter.request(prepared.task.invocation_id, prepared.documents[0])
        before = self.files()
        for index, value in enumerate((None, "", "   ", "\t", MARKER + "\r\n",
                                       MARKER + "\x00", MARKER + "é", MARKER + "\u200b")):
            with self.subTest(case=index):
                expected = "missing_credentials" if value is None else "invalid_credential_format"
                if value is not None:
                    self.env[NAME] = value
                self.assertEqual(pilot.main(["--live"]), 2)
                self.assertEqual(self.output.getvalue().splitlines()[-1], expected)
                with patch.object(api, "_LIVE_APPROVED", True), api._observer.set(
                        SimpleNamespace(prepared=prepared)):
                    self.assertEqual(adapter.dispatch(request), (None, expected))
                self.assertFalse(adapter.attempts)
                self.assertFalse(self.calls)
                self.assertTrue(before == self.files())

    def test_present_and_valid(self):
        self.env[NAME] = MARKER
        self.assertEqual(pilot.main(["--live"]), 0)
        self.assertEqual(self.calls, [api.COUNT, api.CREATE])
        self.assertTrue((self.store / "reports" / pilot.PACKET).exists())

    def test_changed_before_dispatch(self):
        self.env[NAME] = MARKER
        context = pilot._context

        def disappear():
            result = context()
            del self.env[NAME]
            return result

        with patch.object(pilot, "_context", disappear):
            self.assertEqual(pilot.main(["--live"]), 1)
        self.assertIn("missing_credentials", self.output.getvalue())
        self.assertFalse(self.calls)
        with pilot.states._transaction() as db:
            self.assertFalse(db.execute("SELECT 1 FROM sqlite_schema WHERE name='openai_pilot'").fetchone())
            self.assertEqual(db.execute("SELECT count(*) FROM a04_attempts").fetchone(), (0,))

    def test_provider_rejection_is_distinct(self):
        self.env[NAME] = MARKER
        self.status = 401
        self.assertEqual(pilot.main(["--live"]), 1)
        self.assertIn("invalid_credentials", self.output.getvalue())
        self.assertEqual(self.calls, [api.COUNT])
