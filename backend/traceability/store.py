"""Insert-only execution history in the WP04B runtime database."""
import re
from contextlib import contextmanager
from typing import Literal, Self
from uuid import UUID

from pydantic import NonNegativeInt, UUID4, ValidationError, model_validator

from backend import investigations as runtime
from backend.contracts import TraceEvent

ToolName = Literal["get_claim", "get_patient", "get_encounter", "get_remittance",
                   "get_authorization", "find_documents", "extract_pdf_text",
                   "get_payer_rules", "calculate_exposure", "validate_authorization",
                   "get_denial_definition", "validate_recovery_option", "get_case_evidence",
                   "assemble_evidence_package", "get_supplemental_notes"]


SUCCESS_OUTCOMES = ("ok", "not_found", "unsupported", "missing_input",
                    "valid", "invalid", "incomplete", "conflicting")


class Record(TraceEvent):
    """TraceEvent plus run context and optional actual measurements."""
    run_id: UUID4
    parent_task_id: UUID4 | None = None
    tool_name: ToolName | None = None
    outcome: Literal["ok", "not_found", "invalid_input", "technical_failure",
                     "exception", "unsupported", "missing_input", "valid",
                     "invalid", "incomplete", "conflicting"] | None = None
    assessment: Literal["sufficient", "insufficient", "conflicting", "incomplete",
                        "technical_failure"] | None = None
    error_code: Literal["technical_failure", "tool_exception", "timeout",
                        "execution_failed", "invalid_input"] | None = None
    model_name: str | None = None
    input_tokens: NonNegativeInt | None = None
    output_tokens: NonNegativeInt | None = None
    cost_usd_micros: NonNegativeInt | None = None

    @model_validator(mode="after")
    def check_metadata(self) -> Self:
        if self.status == "pending":
            raise ValueError("Record running before a terminal status")
        if self.status == "running" and any(x is not None for x in (
                self.duration_ms, self.output_ref, self.error_code, self.outcome)):
            raise ValueError("Unexpected completion fields on start")
        if self.status == "succeeded" and self.error_code:
            raise ValueError("Success cannot carry an error")
        if (self.kind == "tool") != (self.tool_name is not None):
            raise ValueError("Tool events require a known tool name")
        if self.assessment is not None and (
                self.agent_id != "A03" or self.kind != "agent" or
                self.status != ("failed" if self.assessment == "technical_failure" else "succeeded")):
            raise ValueError("Invalid A03 assessment")
        if self.outcome is not None:
            expected = "succeeded" if self.outcome in SUCCESS_OUTCOMES else "failed"
            if self.kind != "tool" or self.status != expected:
                raise ValueError("Inconsistent tool outcome")
        if self.parent_task_id and not self.parent_invocation_id:
            raise ValueError("Parent task requires a parent invocation")
        for ref in (self.input_ref, self.output_ref):
            if ref is not None and (str(UUID(ref)) != ref or UUID(ref).version != 4):
                raise ValueError("Only opaque UUID4 references are allowed")
        if len(self.evidence) > 64 or any(
                not re.fullmatch(r"[0-9]{1,6}(?:\.[0-9]{1,6}){0,2}", e.source_version)
                for e in self.evidence):
            raise ValueError("Invalid evidence metadata")
        if self.model_name is not None and (
                not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}", self.model_name)
                or self.model_name.lower().startswith(("sk-", "bearer", "api_key"))):
            raise ValueError("Invalid model identifier")
        if self.kind != "model" and any(x is not None for x in (
                self.model_name, self.input_tokens, self.output_tokens, self.cost_usd_micros)):
            raise ValueError("Model metadata requires a model event")
        return self


class TraceFailure(RuntimeError):
    """The trace could not be stored or read reliably."""


class RejectedEvent(ValueError):
    """Duplicate, uncorrelated or out-of-sequence event."""


_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS trace_events (
        sequence INTEGER PRIMARY KEY AUTOINCREMENT,
        event_id TEXT NOT NULL UNIQUE,
        investigation_id TEXT NOT NULL REFERENCES investigations(investigation_id),
        run_id TEXT NOT NULL REFERENCES investigations(run_id),
        invocation_id TEXT NOT NULL,
        parent_id TEXT,
        task_id TEXT NOT NULL,
        attempt_id TEXT NOT NULL,
        terminal INTEGER NOT NULL CHECK(terminal IN (0,1)),
        payload TEXT NOT NULL,
        UNIQUE(attempt_id, terminal)
    ) STRICT""",
    "CREATE INDEX IF NOT EXISTS trace_timeline ON trace_events(investigation_id, sequence)",
    "CREATE INDEX IF NOT EXISTS trace_invocation ON trace_events(invocation_id, sequence)",
    "CREATE INDEX IF NOT EXISTS trace_parent ON trace_events(parent_id, sequence)",
    """CREATE TRIGGER IF NOT EXISTS trace_no_update BEFORE UPDATE ON trace_events
       BEGIN SELECT RAISE(ABORT, 'immutable trace'); END""",
    """CREATE TRIGGER IF NOT EXISTS trace_no_delete BEFORE DELETE ON trace_events
       BEGIN SELECT RAISE(ABORT, 'immutable trace'); END""",
)


@contextmanager
def _transaction(write=False):
    try:
        with runtime._transaction(write=write, operation="trace") as db:
            yield db
    except runtime.StorageError as exc:
        raise TraceFailure("Trace storage failure") from exc


def initialize() -> None:
    """Add trace tables to an initialized runtime without resetting state."""
    with _transaction(write=True) as db:
        for statement in _SCHEMA:
            db.execute(statement)


def _decode(payload):
    try:
        return Record.model_validate_json(payload)
    except ValidationError as exc:
        raise TraceFailure("Unreadable trace record") from exc


def _scope(db, investigation_id, run_id):
    key = runtime._key(investigation_id)
    try:
        meta = runtime._get(db, key)
    except runtime.NotFound as exc:
        raise RejectedEvent("Unknown investigation") from exc
    if meta.run_id != run_id:
        raise RejectedEvent("Run does not belong to investigation")
    return meta


def _correlate(db, event):
    meta = _scope(db, event.investigation_id, event.run_id)
    key = str(meta.investigation_id)
    if any(e.table == "claims" and e.source_id != meta.claim_id for e in event.evidence):
        raise RejectedEvent("Claim evidence belongs to another case")
    for ref in (event.input_ref, event.output_ref):
        if ref is not None and db.execute(
            """SELECT 1 FROM trace_events WHERE investigation_id<>?
               AND (json_extract(payload, '$.input_ref')=? OR json_extract(payload, '$.output_ref')=?)
               LIMIT 1""", (key, ref, ref),
        ).fetchone():
            raise RejectedEvent("Payload reference belongs to another investigation")
    if db.execute("SELECT 1 FROM trace_events WHERE event_id=?", (str(event.event_id),)).fetchone():
        raise RejectedEvent("Duplicate event")
    if db.execute("SELECT 1 FROM trace_events WHERE task_id=? AND investigation_id<>?",
                  (str(event.task_id), key)).fetchone():
        raise RejectedEvent("Task belongs to another investigation")
    if event.parent_invocation_id:
        parent = db.execute(
            "SELECT task_id FROM trace_events WHERE investigation_id=? AND invocation_id=? LIMIT 1",
            (key, str(event.parent_invocation_id)),
        ).fetchone()
        if not parent or (event.parent_task_id and str(event.parent_task_id) != parent[0]):
            raise RejectedEvent("Unknown or mismatched parent")
        event = event.model_copy(update={"parent_task_id": UUID(parent[0])})
    previous = db.execute(
        "SELECT payload FROM trace_events WHERE invocation_id=? ORDER BY sequence DESC LIMIT 1",
        (str(event.invocation_id),),
    ).fetchone()
    if previous:
        last = _decode(previous[0])
        fields = ("investigation_id", "run_id", "agent_id", "task_id", "parent_invocation_id",
                  "kind", "tool_name", "model_name")
        if any(getattr(last, field) != getattr(event, field) for field in fields):
            raise RejectedEvent("Invocation context changed")
    if event.status == "running":
        if previous and last.status == "running":
            raise RejectedEvent("Invocation already running")
        if db.execute("SELECT 1 FROM trace_events WHERE attempt_id=?",
                      (str(event.attempt_id),)).fetchone():
            raise RejectedEvent("Attempt already started")
    elif not previous or last.status != "running" or event.attempt_id != last.attempt_id:
        raise RejectedEvent("No matching open attempt")
    return event


def append(event: Record) -> int:
    """Return committed sequence. Store locators only, never original page text."""
    event = _validated(event)
    with _transaction(write=True) as db:
        return _insert(db, event)


def _validated(event):
    if type(event) is not Record:
        raise RejectedEvent("Expected a trace Record")
    return Record.model_validate(event.model_dump(warnings=False))


def _append(db, event):
    """Use the caller's transaction without bypassing public trace controls."""
    return _insert(db, _validated(event))


def _insert(db, event):
    refs = tuple(e.model_copy(update={"excerpt": "[omitted]"}) if e.kind == "page" else e
                 for e in event.evidence)
    event = _correlate(db, event.model_copy(update={"evidence": refs}))
    cursor = db.execute(
        """INSERT INTO trace_events
           (event_id, investigation_id, run_id, invocation_id, parent_id,
            task_id, attempt_id, terminal, payload) VALUES (?,?,?,?,?,?,?,?,?)""",
        (str(event.event_id), str(event.investigation_id), str(event.run_id),
         str(event.invocation_id), str(event.parent_invocation_id) if event.parent_invocation_id else None,
         str(event.task_id), str(event.attempt_id), event.status != "running",
         event.model_dump_json()),
    )
    return cursor.lastrowid


def timeline(investigation_id: UUID, run_id: UUID, *,
             invocation_id: UUID | None = None, children_of: UUID | None = None) -> tuple[Record, ...]:
    """Return all, one invocation's events, or a parent's direct children."""
    if invocation_id is not None and children_of is not None:
        raise ValueError("Choose one filter")
    with _transaction() as db:
        return _timeline(db, investigation_id, run_id, invocation_id=invocation_id, children_of=children_of)


def _timeline(db, investigation_id, run_id, *, invocation_id=None, children_of=None):
    """Read ordered, scoped records inside the caller's snapshot."""
    key = str(_scope(db, investigation_id, run_id).investigation_id)
    sql = "SELECT payload FROM trace_events WHERE investigation_id=? AND run_id=?"
    args = [key, str(run_id)]
    target = invocation_id if invocation_id is not None else children_of
    if target is not None:
        uid = runtime._key(target)
        if not db.execute("SELECT 1 FROM trace_events WHERE investigation_id=? AND invocation_id=?",
                          (key, uid)).fetchone():
            raise RejectedEvent("Unknown invocation for this investigation")
        sql += " AND invocation_id=?" if invocation_id else " AND parent_id=?"
        args.append(uid)
    return tuple(_decode(row[0]) for row in db.execute(sql + " ORDER BY sequence", args))
