import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from backend.tools import sources
from backend.tools.structured import (
    find_documents, get_authorization, get_encounter, get_patient, get_remittance,
)

MEMBER = "MEM-8123"
PAYER = "PAY-812"
PAIR = (MEMBER, PAYER)
CASES = [
    (get_patient, (MEMBER,), "patients", "patient_id", ["P1", "P2"]),
    (get_encounter, ("ENC-8765",), "encounters", "encounter_id", ["ENC-8765"]),
    (get_remittance, ("CLM-845",), "remittances", "remittance_id", ["R1", "R2"]),
    (get_authorization, PAIR, "authorizations", "auth_record_id", ["A1", "A2"]),
    (find_documents, PAIR, "document_index", "document_id", ["D1", "D2"]),
]

# Deliberately allow multiple remittances to exercise retrieval beyond V1.0's
# single initial payment. Use different payers for the same member.
SCHEMA = """
CREATE TABLE patients(patient_id TEXT PRIMARY KEY, first_name, last_name,
 date_of_birth, member_id, payer_id, plan_id);
INSERT INTO patients VALUES
 ('P2','B','Two','1988-05-01','MEM-8123','PAY-913','Z'),
 ('P1','A','One','1987-05-01','MEM-8123','PAY-812','Y');
CREATE TABLE encounters(encounter_id TEXT PRIMARY KEY, patient_id, encounter_type,
 service_date, procedure_code, procedure_description, provider_id, facility_id,
 department, encounter_status);
INSERT INTO encounters VALUES
 ('ENC-8765','P1','OP','2025-01-01','X','Example','V','F','Dept','DONE');
CREATE TABLE remittances(remittance_id TEXT PRIMARY KEY, claim_id, payer_id,
 adjudication_date, adjudication_status, denial_category, payer_message,
 paid_amount_cents, patient_responsibility_cents);
INSERT INTO remittances VALUES
 ('R2','CLM-845','PAY-812','2025-02-01','DENIED','OTHER','Review',0,0),
 ('R1','CLM-845','PAY-812','2025-01-20','PAID',NULL,'Paid',3211,17);
CREATE TABLE authorizations(auth_record_id TEXT PRIMARY KEY, authorization_id,
 member_id, payer_id, plan_id, procedure_code, facility_id, effective_start_date,
 effective_end_date, authorization_status, record_timestamp);
INSERT INTO authorizations VALUES
 ('A2','Z9','MEM-8123','PAY-812','Y','X','F','2024-12-01','2025-01-31','CANCELLED','T'),
 ('A1','Z9','MEM-8123','PAY-812','Y','X','F','2024-12-01','2025-01-31','APPROVED','T'),
 ('A3','Z8','MEM-8123','PAY-913','Z','X','F','2024-12-01','2025-01-31','APPROVED','T');
CREATE TABLE document_index(document_id TEXT PRIMARY KEY, document_type, member_id,
 payer_id, document_title, received_date, file_path, source_system);
INSERT INTO document_index VALUES
 ('D2','PAYER_CORRESPONDENCE','MEM-8123','PAY-812','B','2025-01-02','b.pdf','S'),
 ('D1','PAYER_CORRESPONDENCE','MEM-8123','PAY-812','A','2025-01-02','a.pdf','S'),
 ('D3','PAYER_CORRESPONDENCE','MEM-8123','PAY-913','C','2025-01-02','c.pdf','S'),
 ('D4','PAYER_POLICY','MEM-8123','PAY-812','Policy','2025-01-02','p.pdf','S');
"""


class StructuredTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(patch.object(sources, "_ROOT", root))
        self.path = root / "data/sources/healthcare_sources.db"
        self.path.parent.mkdir(parents=True)
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript(SCHEMA)

    def test_patient(self):
        rows = get_patient(MEMBER).matches
        self.assertEqual([m.record.payer_id for m in rows], [PAYER, "PAY-913"])

    def test_encounter(self):
        row, = get_encounter("ENC-8765").matches
        self.assertEqual(row.record.patient_id, "P1")
        self.assertEqual(row.record.service_date, "2025-01-01")

    def test_remittance(self):
        first, second = get_remittance("CLM-845").matches
        self.assertIsNone(first.record.denial_category)
        self.assertEqual(first.record.paid_amount_cents, 3211)
        self.assertEqual(second.record.paid_amount_cents, 0)

    def test_authorization(self):
        rows = get_authorization(*PAIR).matches
        self.assertEqual([(m.record.authorization_id, m.record.authorization_status)
                          for m in rows], [("Z9", "APPROVED"), ("Z9", "CANCELLED")])

    def test_correspondence(self):
        rows = find_documents(*PAIR).matches
        self.assertEqual([m.record.file_path for m in rows], ["a.pdf", "b.pdf"])

    def test_provenance_and_order(self):
        for fn, args, table, key, ids in CASES:
            with self.subTest(tool=fn.__name__):
                result = fn(*args)
                self.assertEqual(result.status, "ok")
                self.assertEqual([m.evidence.primary_key for m in result.matches], ids)
                for m in result.matches:
                    self.assertEqual((m.evidence.table, m.evidence.key_column), (table, key))
                    self.assertEqual(getattr(m.record, key), m.evidence.primary_key)

    def test_invalid_and_injection(self):
        for fn, args, *_ in CASES:
            for i, value in enumerate(args):
                for bad in [None, 42, "", value + " ", value + "' OR 1=1 --"]:
                    with self.subTest(tool=fn.__name__, position=i, value=bad):
                        result = fn(*args[:i], bad, *args[i+1:])
                        self.assertEqual((result.status, result.matches), ("invalid_input", ()))
            self.assertEqual(fn(*args).status, "ok")

    def test_no_match(self):
        for fn, args, *_ in CASES:
            for i, value in enumerate(args):
                with self.subTest(tool=fn.__name__, position=i):
                    result = fn(*args[:i], value[:-1] + "0", *args[i+1:])
                    self.assertEqual((result.status, result.matches), ("not_found", ()))

    def test_missing_file(self):
        self.path.unlink()
        self.check_failure("source_missing")
        self.assertFalse(self.path.exists())

    def test_corruption(self):
        self.path.write_bytes(b"invalid fixture database")
        self.check_failure("database_read_failed")

    def check_failure(self, error):
        for fn, args, *_ in CASES:
            with self.subTest(tool=fn.__name__):
                r = fn(*args)
                self.assertEqual((r.status, r.matches, r.error), ("technical_failure", (), error))


class StructuredSmokeTests(unittest.TestCase):
    def test_frozen_access(self):
        from backend.tools.claims import get_claim

        claim = get_claim("CLM-001").claim
        pair = claim.member_id, claim.payer_id
        patient, = get_patient(claim.member_id).matches
        encounter, = get_encounter(claim.encounter_id).matches
        self.assertEqual(patient.record.patient_id, encounter.record.patient_id)
        self.assertEqual(get_remittance(claim.claim_id).matches[0].record.claim_id, claim.claim_id)
        for fn in (get_authorization, find_documents):
            result = fn(*pair)
            self.assertIn(result.status, ("ok", "not_found"))
            for m in result.matches:
                self.assertEqual((m.record.member_id, m.record.payer_id), pair)
