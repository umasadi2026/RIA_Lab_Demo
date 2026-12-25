"""Local, frozen V1.0 sources. Only exact package references are accepted."""
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Iterator

_ROOT = Path(__file__).resolve().parents[2]
_DATABASE = "structured/healthcare_sources.db"
_FILES = {
    _DATABASE: "sources/healthcare_sources.db",
    **{f"unstructured/DOC-{i:03}.pdf": f"documents/DOC-{i:03}.pdf"
       for i in range(1, 6)},
    **{f"configuration/{name}": f"registries/{name}" for name in (
        "business_rules.json", "semantic_mappings.json", "minimal_business_context.md"
    )},
}


def resolve_source(reference: str) -> Path:
    """Resolve an indexed reference, optionally prefixed with runtime/."""
    if type(reference) is not str:
        raise PermissionError("Unapproved source")
    target = _FILES.get(reference.removeprefix("runtime/"))
    if target is None:
        raise PermissionError("Unapproved source")
    path = _ROOT
    for part in ("data", *Path(target).parts):
        path /= part
        if path.is_symlink() or path.is_junction():
            raise PermissionError("Redirected source")
    if path.resolve(strict=True) != path:
        raise PermissionError("Redirected source")
    if not path.is_file():
        raise FileNotFoundError("Expected source file")
    return path


def _authorize(action, table, column, database, origin):
    if action == sqlite3.SQLITE_SELECT or (
        action == sqlite3.SQLITE_READ and database == "main" and origin is None
    ):
        return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY


@contextmanager
def _connection() -> Iterator[sqlite3.Connection]:
    """Internal only. Immutable mode requires the frozen, offline snapshot."""
    uri = resolve_source(_DATABASE).as_uri() + "?mode=ro&immutable=1"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        db.execute("PRAGMA query_only = ON")
        db.set_authorizer(_authorize)
        db.row_factory = sqlite3.Row
        yield db


def _claim_row(claim_id: str) -> sqlite3.Row | None:
    with _connection() as db:
        return db.execute(
            """SELECT claim_id, encounter_id, member_id, payer_id, procedure_code,
                      service_date, facility_id, billed_amount_cents,
                      expected_payment_cents, authorization_reference,
                      submission_date, claim_status
               FROM claims WHERE claim_id = ?""",
            (claim_id,),
        ).fetchone()
