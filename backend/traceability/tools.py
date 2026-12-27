"""WP04 lookups and context-local observation of standalone tools."""
from contextlib import contextmanager
from datetime import UTC, datetime
from time import monotonic_ns
from uuid import uuid4

from backend import investigations
from backend.contracts import EvidenceReference
from backend.tools.claims import get_claim
from backend.tools.structured import get_remittance
from .store import SUCCESS_OUTCOMES, Record, RejectedEvent, TraceFailure, append
from backend.tools._instrument import _parent

_LOOKUPS = {"get_claim": get_claim, "get_remittance": get_remittance}


class ToolTraceFailure(TraceFailure):
    """Tool ran but its terminal event was not recorded."""

    def __init__(self, outcome: str):
        self.outcome = outcome
        super().__init__("Terminal trace failed after tool execution")


def _finish(start, started, outcome, evidence=()):
    failure = outcome not in SUCCESS_OUTCOMES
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


def _references(name, result):
    if name == "validate_authorization":
        return ()  # Nested calls supply actual row locators.
    if name == "extract_pdf_text":
        return tuple(EvidenceReference(kind="page", source_version="1.0", source_id=p.document_id,
                                       page_number=p.page_number, excerpt="[omitted]")
                     for p in result.pages)
    if name in ("get_payer_rules", "get_denial_definition"):
        rules = result.rules if name == "get_payer_rules" else (result.rule,)
        return tuple(EvidenceReference(kind="rule", source_id=r.id, source_version=r.version)
                     for r in rules if r)
    if name == "calculate_exposure":
        return ()  # Arithmetic has no independent source locator.
    rows = (result.evidence,) if name == "get_claim" else tuple(m.evidence for m in result.matches)
    return tuple(EvidenceReference(kind="row", table=r.table, source_id=r.primary_key,
                                   source_version=r.version) for r in rows if r)


_ALLOWED = {
    "A04": {"extract_pdf_text"},
    "A02": {"get_claim", "get_patient", "get_encounter", "get_remittance",
            "calculate_exposure", "get_denial_definition", "get_payer_rules"},
    "A03": {"validate_authorization", "get_claim", "get_patient", "get_encounter",
            "get_authorization", "find_documents", "extract_pdf_text", "get_payer_rules"},
}


@contextmanager
def _observe(parent, name):
    if name not in _ALLOWED.get(parent.agent_id, ()):
        raise TraceFailure("Unsupported tool")
    start = Record(investigation_id=parent.investigation_id, run_id=parent.run_id,
                   agent_id=parent.agent_id, kind="tool", tool_name=name, task_id=parent.task_id,
                   invocation_id=uuid4(), attempt_id=uuid4(), parent_task_id=parent.task_id,
                   parent_invocation_id=parent.invocation_id, timestamp=datetime.now(UTC),
                   status="running")
    try:
        append(start)
    except ValueError as exc:
        raise TraceFailure("Tool start rejected") from exc
    started = monotonic_ns()

    def record(result):
        try:
            refs = _references(name, result)
        except ValueError as exc:
            raise ToolTraceFailure(result.status) from exc
        _finish(start, started, result.status, refs)

    token = _parent.set(start) if name == "validate_authorization" else None
    try:
        yield record
    except TraceFailure:
        # A failed nested append is not a failure of the business tool.
        raise
    except Exception:
        _finish(start, started, "exception")
        raise
    finally:
        if token is not None:
            _parent.reset(token)
