import sqlite3
import unittest
from contextlib import closing
from dataclasses import astuple
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from backend.tools import sources
from backend.tools.claims import get_claim

ROW = ("CLM-731", "E7", "M1", "P3", "X", "2025-03-02", "F4",
       23215, 17501, None, "2025-03-03", "TEST")


class FixtureTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(patch.object(sources, "_ROOT", root))
        self.path = root / "data/sources/healthcare_sources.db"
        self.path.parent.mkdir(parents=True)
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("""CREATE TABLE claims (
                claim_id TEXT PRIMARY KEY, encounter_id TEXT, member_id TEXT,
                payer_id TEXT, procedure_code TEXT, service_date TEXT,
                facility_id TEXT, billed_amount_cents INTEGER,
                expected_payment_cents INTEGER, authorization_reference TEXT,
                submission_date TEXT, claim_status TEXT)""")
            db.executemany("INSERT INTO claims VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                           [ROW, ("CLM-732", *ROW[1:9], "REF", *ROW[10:])])
            db.commit()

    def test_exact_row(self):
        result = get_claim("CLM-731")
        self.assertEqual(result.status, "ok")
        self.assertEqual(astuple(result.claim), ROW)
        self.assertEqual(get_claim("CLM-732").claim.authorization_reference, "REF")

    def test_provenance(self):
        self.assertEqual(astuple(get_claim("CLM-731").evidence),
                         ("CLM-731", "claims", "claim_id",
                          "data/sources/healthcare_sources.db", "1.0"))

    def test_not_found(self):
        result = get_claim("CLM-999")
        self.assertEqual(result.status, "not_found")
        self.assertIsNone(result.claim)
        self.assertIsNone(result.evidence)

    def test_invalid(self):
        for value in [None, 731, [], "", " ", "CLM-１２３", "CLM-73", "CLM-731\n"]:
            with self.subTest(value=value):
                self.assertEqual(get_claim(value).status, "invalid_input")

    def test_injection(self):
        for value in ["CLM-731' OR 1=1 --", "'; DROP TABLE claims; --"]:
            self.assertEqual(get_claim(value).status, "invalid_input")
            self.assertIsNone(sources._claim_row(value))
        self.assertEqual(get_claim("CLM-731").status, "ok")

    def test_missing_database(self):
        self.path.unlink()
        result = get_claim("CLM-731")
        self.assertEqual((result.status, result.error),
                         ("technical_failure", "source_missing"))
        self.assertFalse(self.path.exists())

    def test_corruption(self):
        self.path.write_bytes(b"broken database")
        result = get_claim("CLM-731")
        self.assertEqual((result.status, result.error),
                         ("technical_failure", "database_read_failed"))
        self.assertIsNone(result.evidence)

    def test_denied_paths(self):
        for ref in ["../claims", "/etc/passwd", r"C:\data\secret", "runtime/../x",
                    "unstructured/../DOC-001.pdf", "unstructured/DOC-006.pdf",
                    "configuration/private.json", "structured/healthcare_sources.db?mode=rw"]:
            with self.subTest(ref=ref), self.assertRaises(PermissionError):
                sources.resolve_source(ref)

    def test_redirect(self):
        with patch.object(Path, "is_junction", return_value=True):
            self.assertEqual(get_claim("CLM-731").error, "source_denied")

    def test_missing_document(self):
        with self.assertRaises(FileNotFoundError):
            sources.resolve_source("unstructured/DOC-001.pdf")

    def test_write_protection(self):
        with sources._connection() as db:
            for sql in ["DELETE FROM claims", "DROP TABLE claims",
                        "ATTACH ':memory:' AS other", "PRAGMA query_only=OFF"]:
                with self.subTest(sql=sql), self.assertRaises(sqlite3.DatabaseError):
                    db.execute(sql)
            db.set_authorizer(None)
            self.assertEqual(db.execute("PRAGMA query_only").fetchone()[0], 1)
            db.execute("PRAGMA query_only=OFF")
            with self.assertRaisesRegex(sqlite3.OperationalError, "readonly"):
                db.execute("DELETE FROM claims")


class FrozenSmokeTests(unittest.TestCase):
    def test_mapping(self):
        for ref, relative in sources._FILES.items():
            self.assertEqual(sources.resolve_source("runtime/" + ref),
                             sources._ROOT / "data" / relative)

    def test_lookup(self):
        result = get_claim("CLM-001")
        self.assertEqual(result.status, "ok")
        self.assertEqual(result.claim.claim_id, "CLM-001")
        self.assertEqual(result.evidence.primary_key, result.claim.claim_id)
