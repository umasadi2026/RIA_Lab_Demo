"""Independent inspection of D38 disposable artifacts. No comparative methods."""
import json
import os
import sqlite3
import subprocess
import sys
import unittest
from contextlib import closing, ExitStack
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import UUID

from backend import investigations as states
from backend.agents import a05, a05_runtime as runtime
from backend.tools import documents, evidence_package, supplemental_notes
from tests import wp08e_inputs as inputs


def checksum(raw):
    return sha256(raw).hexdigest()


def snapshot(root):
    return {str(p.relative_to(root)): checksum(p.read_bytes()) for p in root.rglob("*") if p.is_file()}


def rows(folder, sql):
    with closing(sqlite3.connect((folder / "investigations.db").as_uri() + "?mode=ro", uri=True)) as db:
        return db.execute(sql).fetchall()


def verify(root, pin):
    """Use only retained files, custody pin and originals, with all execution paths disabled."""
    check = unittest.TestCase()
    before = snapshot(root)
    manifest = json.loads((root / "manifest.json").read_bytes())
    check.assertEqual(before["manifest.json"], pin)
    source = Path("data/supplemental/wp08_v1")
    registry = json.loads((source / "manifest.json").read_bytes())
    with closing(sqlite3.connect("file:data/sources/healthcare_sources.db?immutable=1&mode=ro", uri=True)) as db:
        row, = db.execute("""SELECT c.claim_id,c.authorization_reference,c.service_date,
                          a.authorization_id,a.effective_start_date,a.effective_end_date,
                          c.billed_amount_cents,c.expected_payment_cents,r.paid_amount_cents
                          FROM claims c JOIN authorizations a USING(member_id,payer_id,procedure_code,facility_id)
                          JOIN remittances r USING(claim_id,payer_id)
                          WHERE c.claim_id='CLM-001' AND a.auth_record_id='AR-001'
                          AND a.authorization_status='APPROVED'
                          AND c.service_date BETWEEN a.effective_start_date AND a.effective_end_date""").fetchall()
    projection = dict(zip(("claim_id", "submitted_reference", "service_date", "authorization_reference",
                           "effective_start", "effective_end"), row[:6]))
    base = root / "assessment"
    (raw, digest), = rows(base, "SELECT payload,digest FROM a05_results")
    binding = manifest["assessment"]
    check.assertEqual(digest, checksum(raw))
    check.assertEqual(binding["assessment_sha256"], digest)
    body = json.loads(raw)
    result = body["result"]
    check.assertEqual((result["billed_cents"], result["expected_payment_cents"], result["paid_amount_cents"]),
                      row[6:])
    check.assertEqual(result["potential_exposure_cents"], row[7] - row[8])
    check.assertEqual(result["correction"]["proposed_value"], row[3])
    page = subprocess.check_output([documents._reader(), "-f", "1", "-l", "1", "-enc", "UTF-8",
                                    "-eol", "unix", "-nopgbrk", "data/documents/DOC-005.pdf", "-"])
    check.assertEqual(result["policy_reference"]["excerpt"].encode(), page)
    check.assertEqual(result["policy_reference"], body["package"]["policy"]["original"])
    check.assertTrue(result["human_approval_required"] and result["simulation_only"])
    check.assertFalse(result["execution_authorized"])
    for table in ("review_requests", "review_decisions"):
        check.assertFalse(rows(base, f"SELECT * FROM {table}"))
    sql = "SELECT payload FROM trace_events ORDER BY sequence"
    timeline = [json.loads(r[0]) for r in rows(base, sql)]
    check.assertEqual(timeline[-1]["event_id"], binding["terminal"])
    check.assertFalse(any(e["tool_name"] == "get_supplemental_notes" for e in timeline))
    check.assertEqual(sum(e["agent_id"] == "A05" and e["kind"] == "agent" for e in timeline), 2)
    check.assertEqual(len(list(base.glob("t05-*.json"))), 2)
    runs, keys, note_ids = {result["run_id"]}, {result["investigation_id"]}, set()
    with ExitStack() as stack:
        def forbidden(*args, **kwargs):
            raise SystemExit(91)

        for module, names in ((runtime, ("run_a05",)), (a05, ("assess_recovery", "_assess_with_evidence",
                                                              "assemble_evidence_package")),
                              (evidence_package, ("assemble_evidence_package",)),
                              (supplemental_notes, ("get_supplemental_notes", "assign_experiment", "_retrieve"))):
            for name in names:
                stack.enter_context(patch.object(module, name, forbidden))
        for i in range(1, 6):
            exp = f"EXP-{i:02}"
            folder = root / exp
            original = (source / (exp + ".json")).read_bytes()
            expected = json.loads(original)
            record = manifest["packets"][exp]
            tool = record["retrieval"]
            check.assertEqual(tool["provenance"], registry["provenance"])
            check.assertEqual(tool["file_sha256"], checksum(original))
            check.assertEqual(tool["manifest_sha256"], checksum((source / "manifest.json").read_bytes()))
            check.assertEqual(tool["classification"], "supplemental_operational_only")
            check.assertEqual(len(expected), 3)
            for j, (note, department) in enumerate(zip(expected, ("Scheduling", "Billing", "Authorization")), 1):
                check.assertEqual((note["note_id"], note["source_department"], note["version"], note["synthetic"]),
                                  (exp + f"-N{j}", department, "1.0", True))
                note_ids.add(note["note_id"])
            stored = (folder / "input.json").read_bytes()
            check.assertEqual(json.loads(stored), dict(assessment=projection, notes=expected))
            check.assertEqual(stored, json.dumps(json.loads(stored), sort_keys=True, ensure_ascii=False,
                                                 separators=(",", ":")).encode())
            events = [json.loads(r[0]) for r in rows(folder, sql)]
            check.assertEqual([e["kind"] for e in events], ["runtime", "tool", "tool", "runtime"])
            check.assertEqual([e["status"] for e in events], ["running", "running", "succeeded", "succeeded"])
            check.assertEqual(events[0], record["parent"])
            runs.add(events[0]["run_id"])
            keys.add(events[0]["investigation_id"])
            receipt = json.loads((folder / tool["receipt"]).read_bytes())
            check.assertEqual(receipt["end_event"], events[2]["event_id"])
            check.assertEqual(receipt["refs"]["assignment"], record["assignment"]["receipt_sha256"])
            check.assertEqual(receipt["refs"]["note_ids"], [n["note_id"] for n in expected])
            for _ in range(2):
                check.assertEqual(inputs.read_packet(root, pin, exp), stored)
            print(exp, len(stored), checksum(stored))
    check.assertEqual((len(runs), len(keys), len(note_ids)), (6, 6, 15))
    check.assertEqual(snapshot(root), before)
    print("reader", os.getpid(), "execution disabled, ten exact reads, unchanged files", len(before))


class PacketTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = Path(cls.enterClassContext(TemporaryDirectory())).resolve() / "inputs"
        cls.pin = inputs.prepare(cls.root)
        cls.exp = "EXP-01"
        cls.folder = cls.root / cls.exp
        cls.path = cls.folder / "input.json"

    def read(self):
        return inputs.read_packet(self.root, self.pin, self.exp)

    def change(self, path, replacement):
        original = path.read_bytes()
        try:
            path.write_bytes(replacement)
            with self.assertRaises((ValueError, runtime.CaptureError)):
                self.read()
        finally:
            path.write_bytes(original)

    def test_independent_sources_and_restart(self):
        child = subprocess.run([sys.executable, "-B", "-m", __name__, str(self.root), self.pin],
                               capture_output=True, timeout=45)
        self.assertEqual(child.returncode, 0, child.stderr)
        self.assertIn(b"ten exact reads", child.stdout)

    def test_pin_and_selector(self):
        for pin, exp in (("0" * 64, self.exp), (self.pin, "../EXP-01"), (self.pin, "EXP-06")):
            with self.assertRaises(ValueError):
                inputs.read_packet(self.root, pin, exp)

    def test_wrong_assignment(self):
        self.change(next(self.folder.glob("*-assignment.json")),
                    next((self.root / "EXP-02").glob("*-assignment.json")).read_bytes())

    def test_substitution(self):
        self.change(self.path, (self.root / "EXP-02/input.json").read_bytes())

    def test_altered_projection(self):
        packet = json.loads(self.path.read_bytes())
        packet["assessment"]["authorization_reference"] = "AUTH-4603"
        self.change(self.path, inputs.canonical(packet))

    def test_note_binding_even_after_local_rehash(self):
        manifest = self.root / "manifest.json"
        old, original = self.path.read_bytes(), manifest.read_bytes()
        for field, wrong in (("note_id", "EXP-02-N1"), ("note_text", "changed"),
                             ("recorded_date", "2026-11-15"), ("source_department", "Billing")):
            with self.subTest(field=field):
                data, meta = json.loads(old), json.loads(original)
                data["notes"][0][field] = wrong
                record = meta["packets"][self.exp]
                record["files"]["input.json"] = checksum(inputs.canonical(data))
                record["note_hashes"][0] = checksum(inputs.canonical(data["notes"][0]))
                try:
                    self.path.write_bytes(inputs.canonical(data))
                    manifest.write_bytes(inputs.canonical(meta))
                    with self.assertRaises(ValueError):
                        inputs.read_packet(self.root, checksum(manifest.read_bytes()), self.exp)
                finally:
                    self.path.write_bytes(old)
                    manifest.write_bytes(original)

    def test_missing_t06_receipt(self):
        path = next(self.folder.glob("*-end.json"))
        original = path.read_bytes()
        try:
            path.unlink()
            with self.assertRaises(ValueError):
                self.read()
        finally:
            path.write_bytes(original)

    def test_damaged_assessment_receipt(self):
        self.change(next((self.root / "assessment").glob("*-end.json")), b"{}")

    def test_stale_version(self):
        base = self.root / "assessment"
        path = base / "investigations.db"
        original = path.read_bytes()
        key = UUID(json.loads((self.root / "manifest.json").read_bytes())["assessment"]["investigation_id"])
        try:
            with inputs.disposable(base):
                state = states.get_state(key)
                newer = state.model_copy(update=dict(investigation_version=5, evidence_version=11))
                states.save_state(key, newer, expected_version=4)
            with self.assertRaisesRegex(runtime.CaptureError, "not_current"):
                self.read()
        finally:
            path.write_bytes(original)

    def test_isolated_reads(self):
        opened = []
        original = Path.open

        def observe(path, *args, **kwargs):
            opened.append(str(path))
            return original(path, *args, **kwargs)

        with patch.object(Path, "open", observe):
            data = self.read()
        for exp in inputs.VARIANTS[1:]:
            self.assertNotIn(exp.encode(), data)
            self.assertFalse(any(exp in name for name in opened))


if __name__ == "__main__":
    verify(Path(sys.argv[1]).absolute(), sys.argv[2])
