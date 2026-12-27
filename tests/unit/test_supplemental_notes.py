"""T06 parser controls use only local in-memory mutations."""
import json
from pathlib import Path
import unittest

from backend.tools import supplemental_notes as t


class NotesContracts(unittest.TestCase):
    def setUp(self):
        self.raw = Path("data/supplemental/wp08_v1/EXP-01.json").read_bytes()
        self.rows = json.loads(self.raw)

    def reject(self, rows):
        with self.assertRaises(t._Invalid):
            t._notes(json.dumps(rows).encode(), "EXP-01")

    def test_shape(self):
        a, b, c = self.rows
        for rows in ([], [a, b], [a, b, c, c], [a, a, c], [c, b, a], [1, b, c], a):
            self.reject(rows)

    def test_identity(self):
        for key, value in (("claim_id", "CLM-002"), ("experiment_id", "EXP-02"),
                           ("version", "1.1"), ("note_id", "EXP-02-N1"),
                           ("source_department", "Billing"), ("source_department", "Unknown")):
            self.reject([dict(self.rows[0], **{key: value}), *self.rows[1:]])

    def test_exact_fields(self):
        for key in self.rows[0]:
            row = self.rows[0].copy()
            del row[key]
            self.reject([row, *self.rows[1:]])
        for change in (dict(synthetic=1), dict(synthetic=False), dict(note_text=" "),
                       dict(note_text=4), dict(schema_version="1.0"), dict(extra=True)):
            self.reject([dict(self.rows[0], **change), *self.rows[1:]])

    def test_dates(self):
        for value in ("20261103", "2026-11-03T00:00", "2026-11-31", None):
            self.reject([dict(self.rows[0], recorded_date=value), *self.rows[1:]])

    def test_bad_json(self):
        for raw in (b"[", b"\xff", self.raw.replace(b'"note_id":', b'"note_id":"x","note_id":')):
            with self.assertRaisesRegex(t._Invalid, "invalid_note_set"):
                t._notes(raw, "EXP-01")

    def test_manifest_structure(self):
        obj = json.loads(Path("data/supplemental/wp08_v1/manifest.json").read_bytes())
        for change in (dict(path="../EXP-01.json"), dict(path="EXP-02.json"),
                       dict(note_count=4), dict(sha256="xx"), dict(extra=1)):
            files = [dict(obj["files"][0], **change), *obj["files"][1:]]
            with self.assertRaises(ValueError):
                t._manifest(json.dumps(dict(obj, files=files)).encode(), "EXP-01.json")

    def test_closed_selectors(self):
        request = t.Selectors(claim_id="CLM-001", experiment_id="EXP-01", dataset_version="1.0")
        self.assertEqual(t._selectors(request), request)
        with self.assertRaises(ValueError):
            t._selectors(request.model_copy(update={"path": "other"}))
