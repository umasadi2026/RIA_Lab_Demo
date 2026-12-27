"""No provider or credential access. All writes use an isolated test store."""
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import UUID

from backend import pilot
from backend.agents import a04_openai as api
from tests.integration.test_a04_openai import envelope
from tests.unit.test_a04_grounding import candidate, decision


class OperatorTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(patch.object(pilot.states, "_RUNTIME", root / "runtime"))
        self.enterContext(patch.object(api.http.client, "HTTPSConnection", side_effect=AssertionError("network")))
        self.enterContext(patch.object(api, "_https", side_effect=AssertionError("live")))
        self.enterContext(patch.object(api.os, "environ", {"ProgramFiles": r"C:\Program Files"}))
        self.folder = pilot.states._RUNTIME / "reports"
        self.folder.mkdir(parents=True)
        self.calls = []

    def post(self, path, body, key, correlation):
        self.calls.append(path)
        if path == api.COUNT:
            return 200, b'{"object":"response.input_tokens","input_tokens":2000}'
        response = envelope()
        response["output"][0]["content"][0]["text"] = candidate(
            decision("Northstar Example Health Plan")).model_dump_json()
        return 200, json.dumps(response).encode()

    def test_no_implicit_live(self):
        self.assertEqual(pilot.main([]), 2)
        self.assertFalse(api._LIVE_APPROVED)
        self.assertFalse(api._https.called)

    def test_missing_store(self):
        with self.assertRaises(pilot.states.StorageError):
            pilot._preflight()
        self.assertFalse((self.folder.parent / "investigations.db").exists())

    def test_declined(self):
        pilot.states.initialize()
        with patch.object(pilot, "ROOT", self.folder.parent.parent), patch.object(pilot, "_integrity"), \
                patch("builtins.input", return_value="no"):
            self.assertEqual(pilot.main(["--live"]), 2)
        self.assertFalse(api._LIVE_APPROVED)
        self.assertFalse(api._https.called)
        self.assertFalse(list(self.folder.iterdir()))

    def test_consumed(self):
        pilot.states.initialize()
        with pilot.states._transaction(write=True) as db:
            db.execute("CREATE TABLE openai_pilot (pilot TEXT)")
            db.execute("INSERT INTO openai_pilot VALUES ('E2-live')")
        with self.assertRaisesRegex(ValueError, "consumed"):
            pilot._preflight()

    def test_configuration(self):
        pilot.states.initialize()
        with patch.object(api, "MODEL", "other"), self.assertRaisesRegex(ValueError, "Policy"):
            pilot._preflight()

    def test_local_case_and_packet(self):
        pilot.states.initialize()
        folder = pilot._preflight()
        code = pilot._execute(api.OpenAIPilot(mock_http=self.post, dummy_key="offline-synthetic"), folder)
        self.assertEqual(code, 1)  # deliberately ambiguous candidate
        self.assertEqual(self.calls, [api.COUNT, api.CREATE])
        packet = json.loads((folder / pilot.PACKET).read_text(encoding="utf-8"))
        self.assertEqual(packet["pages"][0]["document_id"], "DOC-001")
        self.assertEqual(packet["execution"]["result"]["outcome"], "unresolved")
        self.assertEqual(packet["review"]["request"]["candidate"]["verification_status"], "unverified")
        self.assertEqual(pilot.document_reviews.history(
            UUID(packet["execution"]["result"]["investigation_id"])), ())
        report = (folder / pilot.REPORT).read_text(encoding="utf-8")
        self.assertIn("0.003775", report)
        self.assertIn("pending", report)
        self.assertNotIn("offline-synthetic", str(packet))
        with self.assertRaises(pilot.states.InvestigationConflict):
            pilot._preflight()

    def test_count_failure(self):
        pilot.states.initialize()

        def timeout(path, *args):
            self.calls.append(path)
            raise TimeoutError

        adapter = api.OpenAIPilot(mock_http=timeout, dummy_key="offline-synthetic")
        self.assertEqual(pilot._execute(adapter, pilot._preflight()), 1)
        self.assertEqual(self.calls, [api.COUNT])
        self.assertFalse((self.folder / pilot.PACKET).exists())
        report = (self.folder / pilot.REPORT).read_text(encoding="utf-8")
        self.assertIn("not dispatched", report)
        self.assertIn("unresolved", report)
