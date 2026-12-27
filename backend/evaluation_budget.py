"""WP07F accounting only. No transport, live grant or runtime dispatch."""
import sqlite3
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
from backend.investigations import _evaluation_root

_RUNTIME = Path(__file__).resolve().parents[1] / "runtime"
MODEL = "gpt-6.1-terra"
MAX_INPUT, MAX_OUTPUT = 12_000, 4_000  # Output includes reasoning.
CASE_NANOS, TOTAL_NANOS = 35_000_000, 105_000_000
CONTINUATION_NANOS = 70_000_000
_PAIRS = (("CLM-005", "DOC-002"), ("CLM-006", "DOC-003"), ("CLM-007", "DOC-004"))
UNTOUCHED = _PAIRS[1:]
_SCHEMA = """CREATE TABLE offline_wp07f (
    claim TEXT PRIMARY KEY, document TEXT UNIQUE NOT NULL,
    nanos INTEGER NOT NULL CHECK(nanos=35000000),
    phase TEXT NOT NULL CHECK(phase IN
        ('reserved','count_unknown','counted','interpretation_unknown','complete','blocked')),
    inputs INTEGER, outputs INTEGER
) STRICT"""


class Rejected(ValueError):
    """Outside scope, exhausted allocation or invalid transition."""


class StoreError(RuntimeError):
    """Untrusted or unavailable offline ledger."""


@dataclass(frozen=True, slots=True)
class Case:
    claim: str
    document: str

    def __post_init__(self):
        if (type(self.claim) is not str or type(self.document) is not str
                or (self.claim, self.document) not in _PAIRS):
            raise Rejected("Outside fresh scope")


@contextmanager
def _transaction(initialize=False, continuation=False):
    scope = _evaluation_root.get()
    folder = scope or _RUNTIME / "evaluation"
    path = folder / ("reservations.db" if scope else "wp07f_offline.db")
    try:
        for item in (_RUNTIME, folder, path):
            if item.is_symlink() or item.is_junction():
                raise StoreError("Redirected storage")
        if path.exists() and path.stat().st_nlink != 1:
            raise StoreError("Linked ledger")
        if initialize:
            folder.mkdir(parents=True, exist_ok=True)
        uri = path.as_uri() + ("?mode=rwc" if initialize else "?mode=rw")
        with closing(sqlite3.connect(uri, uri=True)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            schema = db.execute("SELECT sql FROM sqlite_schema WHERE sql IS NOT NULL").fetchall()
            if not schema and initialize:
                db.execute(_SCHEMA)
                if continuation:
                    db.execute("PRAGMA user_version = 2")
            elif schema != [(_SCHEMA,)]:
                raise StoreError("Unexpected ledger schema")
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version not in (0, 2) or (initialize and version != (2 if continuation else 0)):
                raise StoreError("Unexpected ledger scope")
            yield db
    except (sqlite3.Error, OSError) as exc:
        raise StoreError("Offline ledger unavailable") from exc


def initialize(*, continuation=False) -> None:
    with _transaction(initialize=True, continuation=continuation):
        pass


def _key(case: Case):
    if type(case) is not Case:
        raise Rejected("Expected a fresh case")
    Case(case.claim, case.document)
    return case.claim, case.document


def reserve(case: Case) -> None:
    key = _key(case)
    with _transaction() as db:
        continuation = db.execute("PRAGMA user_version").fetchone()[0] == 2
        if continuation and key not in UNTOUCHED:
            raise Rejected("Outside continuation scope")
        total = db.execute("SELECT coalesce(sum(nanos),0) FROM offline_wp07f").fetchone()[0]
        if total + CASE_NANOS > (CONTINUATION_NANOS if continuation else TOTAL_NANOS):
            raise Rejected("Aggregate ceiling")
        if not db.execute("""INSERT INTO offline_wp07f VALUES (?, ?, ?, 'reserved', NULL, NULL)
                             ON CONFLICT DO NOTHING""", (*key, CASE_NANOS)).rowcount:
            raise Rejected("Already reserved")


def status(case: Case) -> str | None:
    with _transaction() as db:
        row = db.execute("SELECT phase FROM offline_wp07f WHERE claim=? AND document=?",
                         _key(case)).fetchone()
        return row[0] if row else None


def _advance(case, prior, phase, inputs=None, outputs=None):
    key = _key(case)
    with _transaction() as db:
        if not db.execute("""UPDATE offline_wp07f SET phase=?, inputs=coalesce(?,inputs),
                             outputs=? WHERE claim=? AND document=? AND phase=?""",
                          (phase, inputs, outputs, *key, prior)).rowcount:
            raise Rejected("Missing or spent allocation")


def consume_count(case: Case) -> None:
    """Commit the single offline count slot before any simulated response."""
    _advance(case, "reserved", "count_unknown")


def record_count(case: Case, tokens: int) -> None:
    if type(tokens) is not int or not 1 <= tokens <= MAX_INPUT:
        _advance(case, "count_unknown", "blocked")
        raise Rejected("Invalid count")
    _advance(case, "count_unknown", "counted", inputs=tokens)


def consume_interpretation(case: Case, *, model: str, max_output: int) -> None:
    if model != MODEL or type(model) is not str or type(max_output) is not int or max_output != MAX_OUTPUT:
        raise Rejected("Only the fixed offline profile is supported")
    _advance(case, "counted", "interpretation_unknown")


def record_usage(case: Case, *, inputs: int, outputs: int) -> None:
    """Total output includes reasoning. Never release or recycle unused capacity."""
    key = _key(case)
    with _transaction() as db:
        row = db.execute("""SELECT inputs FROM offline_wp07f WHERE claim=? AND document=?
                            AND phase='interpretation_unknown'""", key).fetchone()
        if not row:
            raise Rejected("Missing or spent allocation")
        valid = (type(inputs) is int and inputs == row[0] and 1 <= inputs <= MAX_INPUT
                 and type(outputs) is int and 0 <= outputs <= MAX_OUTPUT)
        db.execute("UPDATE offline_wp07f SET phase=?, outputs=? WHERE claim=? AND document=?",
                   ("complete" if valid else "blocked", outputs if valid else None, *key))
    if not valid:
        raise Rejected("Usage outside counted profile")
