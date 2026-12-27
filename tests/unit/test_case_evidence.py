"""T04 input and failure boundaries without any case or source reads."""
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

from pydantic import ValidationError

from backend import investigations as states, traceability as trace
from backend.tools.case_evidence import CaseRequest, Retrieval, get_case_evidence


class CaseContract(unittest.TestCase):
    def test_no_fact_overrides(self):
        pins = dict(investigation_id=uuid4(), expected_claim_id="CLM-001", expected_state_version=3)
        for name in ("history", "experiment_id", "reviewed", "paid_amount_cents", "approval"):
            with self.subTest(name=name), self.assertRaises(ValidationError):
                CaseRequest(**pins, **{name: True})

    def test_no_empty_clearance(self):
        with self.assertRaises(ValidationError):
            Retrieval(status="complete", reason="verified_chain")

    def test_invalid_scope_without_database(self):
        with TemporaryDirectory() as folder, patch.object(states, "_RUNTIME", Path(folder)):
            result = get_case_evidence({}, parent=None)
            self.assertEqual(result.status, "invalid_input")
            self.assertIsNone(result.case)
            log, = Path(folder).iterdir()
            self.assertEqual(json.loads(log.read_text())["reason"], "invalid_request")

    def test_no_fallback_channel(self):
        with TemporaryDirectory() as folder:
            file = Path(folder) / "not_a_directory"
            file.touch()
            with patch.object(states, "_RUNTIME", file), self.assertRaises(trace.TraceFailure):
                get_case_evidence(None, parent=None)
