"""Versioned investigation snapshots. Each operation owns one short connection."""
import json
import os
import sqlite3
import sys
from time import monotonic_ns
from contextlib import closing, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator
from uuid import UUID, uuid4

from pydantic import ValidationError

from .contracts import InvestigationState

_RUNTIME = Path(__file__).resolve().parents[1] / "runtime"
_correlation = ContextVar('storage_correlation', default=None)
_evaluation_root = ContextVar("evaluation_root", default=None)
_SCHEMA = (
    """CREATE TABLE investigations (
        investigation_id TEXT PRIMARY KEY,
        claim_id TEXT NOT NULL,
        run_id TEXT NOT NULL UNIQUE,
        budget_cents INTEGER NOT NULL DEFAULT 0 CHECK (budget_cents = 0),
        current_version INTEGER NOT NULL CHECK (current_version > 0),
        active INTEGER NOT NULL CHECK (active IN (0,1))
    ) STRICT""",
    "CREATE UNIQUE INDEX active_claim ON investigations(claim_id) WHERE active = 1",
    """CREATE TABLE snapshots (
        investigation_id TEXT NOT NULL REFERENCES investigations(investigation_id),
        version INTEGER NOT NULL CHECK (version > 0),
        payload TEXT NOT NULL,
        PRIMARY KEY (investigation_id, version)
    ) STRICT""",
    """CREATE TRIGGER no_snapshot_update BEFORE UPDATE ON snapshots
       BEGIN SELECT RAISE(ABORT, 'immutable snapshot'); END""",
    """CREATE TRIGGER no_snapshot_delete BEFORE DELETE ON snapshots
       BEGIN SELECT RAISE(ABORT, 'immutable snapshot'); END""",
)


class StorageError(RuntimeError):
    """Database, schema or stored data failure."""


class NotFound(LookupError):
    """Investigation or requested revision does not exist."""


class VersionConflict(ValueError):
    """The writer's expected revision is stale."""


class InvestigationConflict(ValueError):
    """Duplicate investigation ID or active claim in this store."""


class ActiveClaimConflict(InvestigationConflict):
    """Inspection link captured under the same lock that suppressed creation."""

    def __init__(self, investigation_id: UUID):
        super().__init__("Active investigation for this claim")
        self.investigation_id = investigation_id


@dataclass(frozen=True)
class Investigation:
    investigation_id: UUID
    claim_id: str
    run_id: UUID
    budget_cents: int
    current_version: int
    active: bool


def _diagnose(error, operation, mode, phase, started):
    """Local only. Never log SQL, exception text, paths or application data."""
    record = dict(event="storage_failure", correlation_id=str(_correlation.get() or uuid4()),
                  operation=operation, mode=mode, phase=phase,
                  elapsed_ms=(monotonic_ns() - started) // 1_000_000,
                  sqlite_name=getattr(error, "sqlite_errorname", None),
                  sqlite_code=getattr(error, "sqlite_errorcode", None))
    try:
        print(json.dumps(record), file=sys.stderr, flush=True)
    except Exception:
        try:
            os.write(2, (json.dumps(dict(record, diagnostic_sink_failed=True)) + "\n").encode())
        except Exception:
            pass  # Neither sink may replace the storage exception or trigger a database write.


@contextmanager
def _transaction(*, initialize=False, write=False, operation="investigation") -> Iterator[sqlite3.Connection]:
    phase, started = "open", monotonic_ns()
    root = _evaluation_root.get() or _RUNTIME
    path = root / "investigations.db"
    try:
        if initialize:
            root.mkdir(exist_ok=True)
        for item in (root, path):
            if item.is_symlink() or item.is_junction():
                raise StorageError("Redirected runtime path")
        if path.exists() and path.stat().st_nlink != 1:
            raise StorageError("Linked database")
        mode = "rwc" if initialize else "rw" if write else "ro"
        with closing(sqlite3.connect(path.as_uri() + "?mode=" + mode, uri=True)) as db:
            db.execute("PRAGMA foreign_keys = ON")
            phase, started = "begin", monotonic_ns()
            db.execute("BEGIN IMMEDIATE" if write or initialize else "BEGIN")
            with db:
                phase, started = "schema", monotonic_ns()
                version = db.execute("PRAGMA user_version").fetchone()[0]
                if version == 0 and initialize:
                    if db.execute("SELECT 1 FROM sqlite_schema LIMIT 1").fetchone():
                        raise StorageError("Unexpected unversioned database")
                    for statement in _SCHEMA:
                        db.execute(statement)
                    db.execute("PRAGMA user_version = 1")
                elif version != 1:
                    raise StorageError("Unsupported runtime schema")
                if initialize:
                    actual = {r[0] for r in db.execute(
                        "SELECT sql FROM sqlite_schema WHERE sql IS NOT NULL"
                    )}
                    if not set(_SCHEMA).issubset(actual):
                        raise StorageError("Runtime schema mismatch")
                phase, started = "body", monotonic_ns()
                yield db
                phase, started = "commit", monotonic_ns()
            phase, started = "close", monotonic_ns()
    except (sqlite3.Error, OSError, StorageError) as exc:
        _diagnose(exc, operation, "write" if initialize or write else "read", phase, started)
        if isinstance(exc, StorageError):
            raise
        raise StorageError("Runtime database operation failed") from exc


def initialize() -> None:
    """Create the runtime schema or verify an existing version without resetting it."""
    with _transaction(initialize=True):
        pass


def _key(value: UUID) -> str:
    if not isinstance(value, UUID) or value.version != 4:
        raise ValueError("Expected UUID4 investigation ID")
    return str(value)


def _positive(value: int) -> int:
    if type(value) is not int or not 1 <= value <= 2**63 - 1:
        raise ValueError("Expected a positive SQLite integer")
    return value


def _validate(state: InvestigationState) -> InvestigationState:
    if type(state) is not InvestigationState:
        raise ValueError("Expected InvestigationState")
    # model_copy(update=...) bypasses validation, including for nested evidence.
    return InvestigationState.model_validate(state.model_dump(warnings=False))


def _metadata(row) -> Investigation:
    if row is None:
        raise NotFound("Investigation not found")
    try:
        iid, claim, run, budget, version, active = row
        return Investigation(UUID(iid), claim, UUID(run), budget, version, bool(active))
    except ValueError as exc:
        raise StorageError("Invalid investigation metadata") from exc


def _get(db, key: str) -> Investigation:
    return _metadata(db.execute(
        "SELECT * FROM investigations WHERE investigation_id = ?", (key,)
    ).fetchone())


def _read(row, meta: Investigation) -> InvestigationState:
    if row is None:
        raise StorageError("Missing committed snapshot")
    version, payload = row
    try:
        state = InvestigationState.model_validate_json(payload)
    except ValidationError as exc:
        raise StorageError("Invalid stored snapshot") from exc
    if (state.investigation_id != meta.investigation_id or state.claim_id != meta.claim_id
            or state.investigation_version != version):
        raise StorageError("Inconsistent snapshot identity")
    return state


def _active(state: InvestigationState) -> bool:
    return state.status in ("pending", "running", "blocked")


def _check_unique(db, key, state):
    if not _active(state):
        return
    rows = db.execute(
        "SELECT * FROM investigations WHERE claim_id=? AND active=1 AND investigation_id<>?",
        (state.claim_id, key),
    ).fetchmany(2)
    if rows:
        if len(rows) != 1:
            raise StorageError("Ambiguous active investigation")
        meta = _metadata(rows[0])
        if not _active(_snapshot(db, meta, meta.current_version)):
            raise StorageError("Inconsistent active investigation")
        raise ActiveClaimConflict(meta.investigation_id)


def _append(db, state):
    db.execute("INSERT INTO snapshots VALUES (?, ?, ?)",
               (str(state.investigation_id), state.investigation_version, state.model_dump_json()))


def create_investigation(state: InvestigationState) -> Investigation:
    """Supply a new state at revision one. The contract generates its UUID by default."""
    state = _validate(state)
    key = _key(state.investigation_id)
    if state.investigation_version != 1:
        raise ValueError("Initial revision must be 1")
    with _transaction(write=True) as db:
        if db.execute("SELECT 1 FROM investigations WHERE investigation_id=?", (key,)).fetchone():
            raise InvestigationConflict("Investigation ID already exists")
        _check_unique(db, key, state)
        db.execute("""INSERT INTO investigations
                      (investigation_id, claim_id, run_id, current_version, active)
                      VALUES (?, ?, ?, 1, ?)""",
                   (key, state.claim_id, str(uuid4()), _active(state)))
        _append(db, state)
        return _get(db, key)


def get_investigation(investigation_id: UUID) -> Investigation:
    with _transaction() as db:
        return _get(db, _key(investigation_id))


def _snapshot(db, meta, version):
    return _read(db.execute(
        "SELECT version, payload FROM snapshots WHERE investigation_id=? AND version=?",
        (str(meta.investigation_id), version),
    ).fetchone(), meta)


def get_state(investigation_id: UUID, version: int | None = None) -> InvestigationState:
    with _transaction() as db:
        meta = _get(db, _key(investigation_id))
        return _state(db, meta, version)


def _state(db, meta, version):
    revision = meta.current_version if version is None else _positive(version)
    if revision > meta.current_version:
        raise NotFound("Revision not found")
    return _snapshot(db, meta, revision)


def save_state(investigation_id: UUID, state: InvestigationState, *,
               expected_version: int) -> InvestigationState:
    with _saving_state(investigation_id, state, expected_version=expected_version) as (_, validated):
        return validated


@contextmanager
def _saving_state(investigation_id, state, *, expected_version):
    """Allow an internal version-bound detail insert before snapshot commit."""
    key = _key(investigation_id)
    state = _validate(state)
    _positive(expected_version)
    if state.investigation_id != investigation_id:
        raise ValueError("Investigation ID mismatch")
    with _transaction(write=True, operation="snapshot_save") as db:
        meta = _get(db, key)
        if meta.current_version != expected_version:
            raise VersionConflict("Reload current state before retrying")
        if state.claim_id != meta.claim_id or state.investigation_version != expected_version + 1:
            raise ValueError("Claim must match and revision must advance by one")
        previous = _snapshot(db, meta, expected_version)
        if state.evidence_version < previous.evidence_version:
            raise ValueError("Evidence version cannot decrease")
        _check_unique(db, key, state)
        changed = db.execute("""UPDATE investigations SET current_version=?, active=?
                                WHERE investigation_id=? AND current_version=?""",
                             (state.investigation_version, _active(state), key, expected_version))
        if changed.rowcount != 1:
            raise VersionConflict("Concurrent revision")
        _append(db, state)
        yield db, state


def get_history(investigation_id: UUID) -> tuple[InvestigationState, ...]:
    with _transaction() as db:
        key = _key(investigation_id)
        meta = _get(db, key)
        rows = db.execute(
            "SELECT version, payload FROM snapshots WHERE investigation_id=? ORDER BY version",
            (key,),
        )
        history = tuple(_read(row, meta) for row in rows)
        if len(history) != meta.current_version or history[-1].investigation_version != len(history):
            raise StorageError("Incomplete investigation history")
        return history


def list_investigations(*, limit: int = 25, offset: int = 0) -> tuple[Investigation, ...]:
    if _positive(limit) > 100 or type(offset) is not int or not 0 <= offset < 2**63:
        raise ValueError("Expected limit 1–100 and nonnegative offset")
    with _transaction() as db:
        return tuple(_metadata(row) for row in db.execute(
            "SELECT * FROM investigations ORDER BY investigation_id LIMIT ? OFFSET ?",
            (limit, offset),
        ))
