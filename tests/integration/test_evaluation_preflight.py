"""Exercise the owner function in a distinct launch namespace, with no live resources."""
import importlib.util
import io
import logging
import os
import sqlite3
import unittest
from contextlib import closing, redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

from backend import evaluation_batch as batch, resume_pilot
from backend.agents import a04_openai as api


class OperatorPreflight(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.root = self.folder / "operator-test"
        self.marker = self.folder / "operator-test.claimed"
        self.secret = uuid4().hex
        self.env = {"OPENAI_API_KEY": self.secret}
        self.out = io.StringIO()
        self.enterContext(redirect_stdout(self.out))
        self.enterContext(redirect_stderr(self.out))
        handler = logging.StreamHandler(self.out)
        logging.getLogger().addHandler(handler)
        self.addCleanup(logging.getLogger().removeHandler, handler)
        self.network = self.enterContext(patch("socket.socket.connect", side_effect=AssertionError("blocked")))
        self.https = self.enterContext(patch("http.client.HTTPSConnection", side_effect=AssertionError("blocked")))
        # Like -m, execute the entry module in its own namespace. Do not invoke its CLI guard.
        spec = importlib.util.spec_from_file_location("isolated_operator", batch.__file__)
        self.entry = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.entry)
        self.https.assert_not_called()
        self.assertFalse(self.entry._OWNER_GRANT)
        self.entry.os = SimpleNamespace(environ=self.env, fsync=os.fsync, path=os.path)
        self.entry.sys = SimpleNamespace(argv=["operator", "--owner-live"], stdin=Mock())
        self.entry.sys.stdin.isatty.return_value = True
        self.entry._LIVE = self.root
        self.answers = [batch.base._RECEIPT, batch._CONFIRM]
        self.input = self.enterContext(patch("builtins.input", side_effect=self.answers))

    def tearDown(self):
        self.network.assert_not_called()
        self.assertFalse(any((batch._OWNER_GRANT, self.entry._OWNER_GRANT,
                              api._LIVE_APPROVED, resume_pilot._OWNER_GRANT)))
        self.assertIsNone(self.entry._authorized.get())
        self.assertIsNone(self.entry._current.get())
        self.assertFalse(self.secret in self.out.getvalue())
        for p in self.folder.rglob("*"):
            if p.is_file():
                self.assertFalse(self.secret.encode() in p.read_bytes())

    def invoke(self):
        with patch.object(self.entry, "_OWNER_GRANT", True):
            self.entry.owner_main()

    def rejected(self, error=PermissionError):
        with self.assertRaises(error) as stopped:
            self.invoke()
        self.assertFalse(self.secret in str(stopped.exception))
        self.assertFalse(list(self.folder.iterdir()))
        self.https.assert_not_called()

    def test_disabled_import_and_command(self):
        with self.assertRaises(PermissionError):
            self.entry.owner_main()
        self.input.assert_not_called()
        self.https.assert_not_called()
        self.assertFalse(list(self.folder.iterdir()))

    def test_offline_extra_args_and_noninteractive(self):
        for args in ([], ["--offline"], ["--owner-live", "extra"], ["--owner-live"]):
            self.entry.sys.argv = ["operator", *args]
            self.entry.sys.stdin.isatty.return_value = args != ["--owner-live"]
            self.rejected()
        self.input.assert_not_called()

    def test_incorrect_receipt(self):
        self.input.side_effect = ["0" * 64]
        self.rejected()
        self.assertEqual(self.input.call_count, 1)

    def test_cancel_and_unexpected_input(self):
        for response, error in (("", PermissionError), ("Y", PermissionError),
                                (batch._CONFIRM + " ", PermissionError),
                                (EOFError(), EOFError), (KeyboardInterrupt(), KeyboardInterrupt)):
            self.input.side_effect = [self.answers[0], response]
            self.rejected(error)

    def test_shared_validator(self):
        for value in (None, "", " ", self.secret + "\n", "\0", "\u00e9"):
            self.env.clear()
            if value is not None:
                self.env["OPENAI_API_KEY"] = value
            self.input.side_effect = self.answers
            with patch.object(api, "credential_error", wraps=api.credential_error) as validator:
                self.rejected()
                self.assertEqual(validator.call_count, 1)

    def test_lost_credential_before_claim(self):
        integrity = self.entry._integrity

        def check():
            result = integrity()
            if check.called:
                self.env.clear()
            check.called = True
            return result

        check.called = False
        with patch.object(self.entry, "_integrity", check):
            self.rejected()

    def test_existing_marker(self):
        self.marker.write_bytes(b"used")
        with self.assertRaises(FileExistsError):
            self.invoke()
        self.assertFalse(self.root.exists())
        self.assertEqual(self.marker.read_bytes(), b"used")
        self.https.assert_not_called()

    def test_owner_to_mock_transport_and_consumed_slot(self):
        calls = []

        class OfflineConnection:
            def request(inner, method, path, payload, headers):
                calls.append((method, path, headers["Authorization"] == "Bearer " + self.secret))

            def getresponse(inner):
                # A reflected dummy secret must never reach the retained test record.
                return SimpleNamespace(status=200, read=lambda size: self.secret.encode())

            def close(inner):
                pass

        with patch("http.client.HTTPSConnection", return_value=OfflineConnection()):
            self.invoke()
        self.assertEqual(calls, [("POST", api.COUNT, True)])
        with closing(sqlite3.connect((self.root / "reservations.db").as_uri() + "?mode=ro", uri=True)) as db:
            self.assertEqual(db.execute("SELECT claim,phase FROM offline_wp07f").fetchall(),
                             [("CLM-005", "count_unknown")])
        self.assertFalse((self.root / "DOC-002-count-response.json").exists())
        self.input.side_effect = self.answers
        with self.assertRaises(FileExistsError):
            self.invoke()
        self.https.assert_not_called()
