"""Synthetic WP04B acceptance checks. Never open the working runtime database."""
import sqlite3
import subprocess
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from unittest.mock import patch
from uuid import uuid4

from backend import investigations as store
from backend.contracts import EvidenceReference, InvestigationState


def initial(claim="CLM-891"):
    return InvestigationState(claim_id=claim, investigation_version=1, evidence_version=1,
                              evidence_status="missing", gaps=("No source yet",), status="pending")


def revised(state, **updates):
    return state.model_copy(update={"investigation_version": state.investigation_version + 1,
                                    **updates})


class StoreTests(unittest.TestCase):
    def setUp(self):
        temp = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.root = temp / "runtime"
        self.path = self.root / "investigations.db"
        self.enterContext(patch.object(store, "_RUNTIME", self.root))
        store.initialize()
        self.state = initial()
        self.key = self.state.investigation_id

    def test_creation_and_retrieval(self):
        created = store.create_investigation(self.state)
        self.assertEqual(store.get_investigation(self.key), created)
        self.assertEqual(store.get_state(self.key), self.state)
        self.assertEqual(created.budget_cents, 0)
        self.assertEqual(created.current_version, 1)
        self.assertIsNone(store.get_state(self.key).paid_amount_cents)

    def test_version_update_and_history(self):
        store.create_investigation(self.state)
        refs = tuple(EvidenceReference(kind="row", source_version="1.0",
                                       source_id=key, table="authorizations")
                     for key in ("AR-881", "AR-882"))
        page = EvidenceReference(kind="page", source_version="1.0", source_id="DOC-871",
                                 page_number=2, excerpt="Synthetic only", origin="model_extracted")
        second = revised(self.state, status="blocked", conflicts=("Opposing records",),
                         evidence_status="conflicting", evidence=(*refs, page),
                         evidence_version=2, paid_amount_cents=0, task_ids=(uuid4(),))
        third = revised(second, checkpoint_id=uuid4())
        store.save_state(self.key, second, expected_version=1)
        store.save_state(self.key, third, expected_version=2)
        self.assertEqual(store.get_state(self.key), third)
        self.assertEqual(store.get_state(self.key, 2), second)
        self.assertEqual(store.get_history(self.key), (self.state, second, third))
        self.assertEqual(store.get_investigation(self.key).current_version, 3)

    def test_reinitialize_and_reopen(self):
        created = store.create_investigation(self.state)
        # Each call closes its connection. A fresh store initialization retains data.
        store.initialize()
        self.assertEqual(store.get_investigation(self.key), created)
        self.assertEqual(store.get_history(self.key), (self.state,))

    def test_identity_and_isolation(self):
        a = store.create_investigation(self.state)
        b = store.create_investigation(initial("CLM-892"))
        self.assertNotEqual(a.investigation_id, b.investigation_id)
        self.assertNotEqual(a.run_id, b.run_id)
        with self.assertRaises(store.InvestigationConflict):
            store.create_investigation(self.state)
        with self.assertRaises(ValueError):
            store.save_state(b.investigation_id, revised(self.state), expected_version=1)
        with self.assertRaises(ValueError):
            store.save_state(self.key, revised(self.state, claim_id=b.claim_id), expected_version=1)
        store.save_state(self.key, revised(self.state), expected_version=1)
        self.assertEqual(store.get_investigation(b.investigation_id), b)

    def test_listing(self):
        store.create_investigation(self.state)
        store.create_investigation(initial("CLM-893"))
        self.assertEqual(store.list_investigations(),
                         store.list_investigations(limit=1) + store.list_investigations(limit=1, offset=1))
        for kwargs in (dict(limit=0), dict(limit=101), dict(limit=True), dict(offset=-1)):
            with self.assertRaises(ValueError):
                store.list_investigations(**kwargs)

    def test_invalid_states(self):
        with self.assertRaises(ValueError):
            store.create_investigation(revised(self.state))
        store.create_investigation(self.state)
        for changes in (dict(investigation_version=3), dict(status="unknown"),
                        dict(expected_payment_cents=-1), dict(evidence_status="conflicting"),
                        dict(investigation_version=1)):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                store.save_state(self.key, revised(self.state, **changes), expected_version=1)
        with self.assertRaises(ValueError):
            store.save_state(self.key, revised(self.state), expected_version=True)
        self.assertEqual(store.get_history(self.key), (self.state,))

    def test_stale(self):
        store.create_investigation(self.state)
        second = revised(self.state, status="running")
        store.save_state(self.key, second, expected_version=1)
        with self.assertRaises(store.VersionConflict):
            store.save_state(self.key, revised(self.state, status="blocked"), expected_version=1)
        self.assertEqual(store.get_state(self.key), second)

    def test_atomic_failure_after_pointer_change(self):
        store.create_investigation(self.state)
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("""CREATE TRIGGER fail_insert BEFORE INSERT ON snapshots
                          BEGIN SELECT RAISE(ABORT, 'fixture failure'); END""")
        with self.assertRaises(store.StorageError):
            store.save_state(self.key, revised(self.state, status="failed"), expected_version=1)
        self.assertEqual(store.get_state(self.key), self.state)
        self.assertTrue(store.get_investigation(self.key).active)
        self.assertEqual(store.get_history(self.key), (self.state,))

    def test_snapshot_guards(self):
        store.create_investigation(self.state)
        with closing(sqlite3.connect(self.path)) as db:
            for sql in ("UPDATE snapshots SET version=2", "DELETE FROM snapshots"):
                with self.assertRaises(sqlite3.IntegrityError):
                    db.execute(sql)
        self.assertEqual(store.get_state(self.key), self.state)

    def test_missing(self):
        for operation in (store.get_state, store.get_history, store.get_investigation):
            with self.assertRaises(store.NotFound):
                operation(self.key)
        with self.assertRaises(store.NotFound):
            store.save_state(self.key, revised(self.state), expected_version=1)
        store.create_investigation(self.state)
        with self.assertRaises(store.NotFound):
            store.get_state(self.key, 2)

    def test_database_failure(self):
        self.path.unlink()
        with self.assertRaises(store.StorageError):
            store.get_investigation(self.key)
        self.assertFalse(self.path.exists())
        self.path.write_bytes(b"broken database")
        with self.assertRaises(store.StorageError):
            store.initialize()

    def test_unknown_schema(self):
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("PRAGMA user_version=17")
        with self.assertRaises(store.StorageError):
            store.initialize()

    def test_concurrent_writers(self):
        store.create_investigation(self.state)
        barrier = Barrier(2)

        def save(status):
            barrier.wait(timeout=5)
            try:
                store.save_state(self.key, revised(self.state, status=status), expected_version=1)
                return "saved"
            except store.VersionConflict:
                return "stale"

        with ThreadPoolExecutor(2) as pool:
            self.assertCountEqual(pool.map(save, ["running", "blocked"]), ["saved", "stale"])
        self.assertEqual(len(store.get_history(self.key)), 2)

    def test_local_active_index(self):
        barrier = Barrier(2)

        def start(state):
            barrier.wait(timeout=5)
            try:
                store.create_investigation(state)
                return "created"
            except store.InvestigationConflict:
                return "collision"

        with ThreadPoolExecutor(2) as pool:
            self.assertCountEqual(pool.map(start, [self.state, initial()]), ["created", "collision"])
        self.assertEqual(len(store.list_investigations()), 1)

    def test_runtime_excluded(self):
        repo = Path(__file__).resolve().parents[2]
        subprocess.run(["git", "check-ignore", "-q", "--", "runtime/investigations.db"],
                       cwd=repo, check=True)
