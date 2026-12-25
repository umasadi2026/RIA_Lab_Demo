"""Optional instrumentation for the two demonstrated WP03 lookups."""
from datetime import UTC, datetime
from time import monotonic_ns
from uuid import uuid4

from backend import investigations
from backend.contracts import EvidenceReference
from backend.tools.claims import get_claim
from backend.tools.structured import get_remittance
from .store import Record, RejectedEvent, TraceFailure, append

_LOOKUPS = {"get_claim": get_claim, "get_remittance": get_remittance}


class ToolTraceFailure(TraceFailure):
    """Tool ran but its terminal event was not recorded."""

    def __init__(self, outcome: str):
        self.outcome = outcome
        super().__init__("Terminal trace failed after tool execution")


def _finish(start, started, outcome, evidence=()):
    failure = outcome not in ("ok", "not_found")
    end = start.model_copy(update={
        "event_id": uuid4(), "timestamp": datetime.now(UTC),
        "duration_ms": (monotonic_ns() - started) // 1_000_000,
        "status": "failed" if failure else "succeeded", "outcome": outcome,
        "error_code": ("tool_exception" if outcome == "exception" else outcome) if failure else None,
        "evidence": evidence,
    })
    try:
        append(end)
    except (TraceFailure, ValueError) as exc:
        raise ToolTraceFailure(outcome) from exc


def trace_tool(context: Record):
    """Execute an allowlisted lookup for the investigation's own claim.

    Caller supplies correlation and optional opaque input reference. Actual
    timestamps are measured here. Arguments and returned payloads stay local.
    """
    if type(context) is not Record:
        raise RejectedEvent("Expected a trace Record")
    context = Record.model_validate(context.model_dump(warnings=False))
    if context.status != "running" or context.tool_name not in _LOOKUPS or context.evidence:
        raise RejectedEvent("Expected a supported lookup start without evidence")
    try:
        claim_id = investigations.get_investigation(context.investigation_id).claim_id
    except investigations.StorageError as exc:
        raise TraceFailure("Investigation storage unavailable") from exc
    except investigations.NotFound as exc:
        raise RejectedEvent("Unknown investigation") from exc
    start = context.model_copy(update={"timestamp": datetime.now(UTC)})
    append(start)
    started = monotonic_ns()
    try:
        result = _LOOKUPS[start.tool_name](claim_id)
    except Exception:
        _finish(start, started, "exception")
        raise
    if start.tool_name == "get_claim":
        refs = (result.evidence,) if result.evidence else ()
    else:
        refs = tuple(match.evidence for match in result.matches)
    try:
        evidence = tuple(EvidenceReference(kind="row", table=ref.table,
                                           source_id=ref.primary_key, source_version=ref.version)
                         for ref in refs)
    except ValueError as exc:
        raise ToolTraceFailure(result.status) from exc
    _finish(start, started, result.status, evidence)
    return result
