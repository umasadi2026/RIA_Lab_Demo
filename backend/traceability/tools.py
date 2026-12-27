"""WP04 lookups and context-local observation of standalone tools."""
from contextlib import contextmanager
import json
from datetime import UTC, datetime
from time import monotonic_ns
from uuid import uuid4

from backend import investigations
from backend.contracts import EvidenceReference
from backend.tools.claims import get_claim
from backend.tools.structured import get_remittance
from .store import SUCCESS_OUTCOMES, Record, RejectedEvent, TraceFailure, append, timeline
from backend.tools._instrument import _parent

_LOOKUPS = {"get_claim": get_claim, "get_remittance": get_remittance}


class ToolTraceFailure(TraceFailure):
    """Tool ran but its terminal event was not recorded."""

    def __init__(self, outcome: str):
        self.outcome = outcome
        super().__init__("Terminal trace failed after tool execution")


def record_case_failure(attempt_id, started, reason):
    """No case attachment for an unbound request or failed trace write."""
    root = investigations._evaluation_root.get() or investigations._RUNTIME
    try:
        if root.is_symlink() or root.is_junction():
            raise OSError("Redirected audit path")
        root.mkdir(exist_ok=True)
        with (root / f"t04-{attempt_id}.json").open("x", encoding="utf-8") as stream:
            json.dump(dict(tool="get_case_evidence", attempt_id=str(attempt_id),
                           timestamp=datetime.now(UTC).isoformat(), status="failed",
                           duration_ms=(monotonic_ns() - started) // 1_000_000,
                           reason=reason), stream)
    except OSError as exc:
        raise TraceFailure("T04 fallback audit unavailable") from exc


def finish_case_read(start, started, result):
    outcomes = {"complete": "ok", "blocked": "incomplete", "not_found": "not_found",
                "technical_failure": "technical_failure"}
    refs = result.case.evidence if result.case else ()
    _finish(start, started, outcomes.get(result.status, "invalid_input"), refs)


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


class PackageAudit:
    """One T05 attempt. T04 owns its own peer events and must see no open tool."""
    def __init__(self):
        self.attempt = uuid4()
        self.started = monotonic_ns()
        self.links = []
        self.receipt("running", "started")

    def receipt(self, status, reason):
        root = investigations._evaluation_root.get() or investigations._RUNTIME
        phase = "start" if status == "running" else "end"
        try:
            if root.is_symlink() or root.is_junction():
                raise OSError("Redirected runtime")
            root.mkdir(exist_ok=True)
            with (root / f"t05-{self.attempt}-{phase}.json").open("x", encoding="utf-8") as f:
                json.dump(dict(tool="assemble_evidence_package", attempt_id=str(self.attempt),
                               timestamp=datetime.now(UTC).isoformat(), status=status, reason=reason,
                               duration_ms=(monotonic_ns() - self.started) // 1_000_000,
                               events=self.links), f)
        except OSError as exc:
            raise TraceFailure("Assembly receipt unavailable") from exc

    def bind(self, parent):
        self.parent = parent
        self.events = timeline(parent.investigation_id, parent.run_id)
        if [e for e in self.events if e.invocation_id == parent.invocation_id] != [parent]:
            raise TraceFailure("Unbound caller")

    def _pair(self, name, status, expected=None):
        p = self.parent
        current = timeline(p.investigation_id, p.run_id)
        if len(current) != len(self.events) + 2 or current[:-2] != self.events:
            raise TraceFailure("Missing or concurrent assembly activity")
        start, end = current[-2:]
        if (start.status != "running" or end.status == "running"
                or start.attempt_id != end.attempt_id or start.invocation_id != end.invocation_id
                or (expected is not None and start != expected)
                or any(e.kind != "tool" or e.tool_name != name or e.agent_id != p.agent_id
                       or e.task_id != p.task_id or e.parent_task_id != p.task_id
                       or e.run_id != p.run_id or e.investigation_id != p.investigation_id
                       or e.parent_invocation_id != p.invocation_id for e in (start, end))):
            raise TraceFailure("Unbound assembly trace")
        self.events = current
        self.links.append(dict(schema_version="1.0", tool=name, outcome=status, invocation_id=str(end.invocation_id),
                               attempt_id=str(end.attempt_id), start=str(start.event_id),
                               terminal=str(end.event_id)))
        return end

    def retrieval(self, result):
        if result.status not in ("complete", "blocked"):
            # T04 can reject before starting a case event. Never invent a pair.
            p = self.parent
            if timeline(p.investigation_id, p.run_id) == self.events:
                return
            end = self._pair("get_case_evidence", result.status)
            if end.status != "failed" or end.evidence:
                raise TraceFailure("Unexpected T04 failure trace")
            return
        end = self._pair("get_case_evidence", result.status)
        refs = tuple(r.model_copy(update={"excerpt": "[omitted]"}) if r.kind == "page" else r
                     for r in result.case.evidence) if result.case else ()
        if (end.status != "succeeded" or end.evidence != refs
                or end.outcome != ("ok" if result.status == "complete" else "incomplete")):
            raise TraceFailure("T04 outcome mismatch")

    def step(self, name, call, refs=None):
        p = self.parent
        if name not in {"get_claim", "get_authorization", "get_payer_rules", "calculate_exposure",
                        "validate_recovery_option", "extract_pdf_text", "assemble_evidence_package"}:
            raise TraceFailure("Outside assembly scope")
        start = Record(investigation_id=p.investigation_id, run_id=p.run_id, agent_id=p.agent_id,
                       task_id=p.task_id, parent_task_id=p.task_id, parent_invocation_id=p.invocation_id,
                       invocation_id=uuid4(), attempt_id=uuid4(), input_ref=str(self.attempt),
                       kind="tool", tool_name=name, timestamp=datetime.now(UTC), status="running")
        append(start)
        since = monotonic_ns()
        try:
            result = call()
            status = result.status
            evidence = refs(result) if refs else _references(name, result)
            outcome = {"supported": "valid", "clarification_required": "incomplete",
                       "complete": "ok", "blocked": "incomplete", "rejected": "invalid_input"}.get(status, status)
        except Exception:
            _finish(start, since, "exception")
            self._pair(name, "exception", start)
            raise
        _finish(start, since, outcome, evidence)
        end = self._pair(name, status, start)
        if end.outcome != outcome:
            raise TraceFailure("Assembly outcome mismatch")
        return result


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


class ScopeError(ValueError):
    """No verified supplemental execution binding."""


class NotesAudit:
    """One redacted T06 receipt pair. Only verified runtime parents get tool events."""
    tool = "get_supplemental_notes"

    @staticmethod
    def root():
        root = investigations._evaluation_root.get() or investigations._RUNTIME
        if root.is_symlink() or root.is_junction() or root.resolve(strict=True) != root:
            raise TraceFailure("Redirected notes audit")
        return root

    @staticmethod
    def scope(parent):
        if (type(parent) is not Record or parent.status != "running"
                or parent.kind != "runtime" or parent.agent_id != "A05"):
            raise ScopeError
        try:
            meta = investigations.get_investigation(parent.investigation_id)
            if not meta.active or meta.claim_id != "CLM-001" or meta.run_id != parent.run_id:
                raise ScopeError
            events = timeline(parent.investigation_id, parent.run_id)
        except (investigations.NotFound, RejectedEvent):
            raise ScopeError from None
        running = {e.attempt_id: e for e in events}
        if ([e for e in events if e.invocation_id == parent.invocation_id] != [parent]
                or any(e.status == "running" and e != parent for e in running.values())):
            raise ScopeError
        return meta.current_version, events

    def __init__(self):
        self.started = monotonic_ns()
        self.attempt, self.invocation = uuid4(), uuid4()
        self.refs = {}
        self.links = dict(attempt_id=str(self.attempt), invocation_id=str(self.invocation))
        self.start = None
        try:
            self.directory = self.root()
            self.opening = self.write("start", "running", "started")
        except OSError:
            raise TraceFailure("Notes audit unavailable") from None

    def _read_receipt(self, path):
        try:
            if (path.is_symlink() or not path.is_file() or path.stat().st_nlink != 1
                    or path.resolve(strict=True) != path):
                raise TraceFailure("Interrupted notes audit")
            return json.loads(path.read_bytes())
        except (ValueError, OSError, RecursionError):
            raise TraceFailure("Unreadable notes audit") from None

    def write(self, phase, status, reason):
        path = self.directory / f"t06-{self.attempt}-{phase}.json"
        try:
            if self.root() != self.directory:
                raise TraceFailure("Changed audit root")
            record = dict(tool=self.tool, timestamp=datetime.now(UTC).isoformat(),
                          duration_ms=(monotonic_ns() - self.started) // 1_000_000,
                          status=status, reason=reason, **self.links, refs=self.refs.copy())
            with path.open("x", encoding="utf-8") as f:
                json.dump(record, f)
            if self._read_receipt(path) != record:
                raise TraceFailure("Notes receipt mismatch")
            return record
        except OSError:
            raise TraceFailure("Notes receipt unavailable") from None

    def begin(self, parent, assignment):
        self.version, self.events = self.scope(parent)
        self.parent = parent
        self.links.update(investigation_id=str(parent.investigation_id), run_id=str(parent.run_id),
                          task_id=str(parent.task_id), parent_invocation_id=str(parent.invocation_id),
                          parent_attempt_id=str(parent.attempt_id))
        starts = {e.attempt_id: e for e in self.events if e.status == "running"}
        for event in self.events:
            if event.tool_name != self.tool or event.status == "running":
                continue
            for phase in ("start", "end"):
                path = self.directory / f"t06-{event.attempt_id}-{phase}.json"
                try:
                    receipt = self._read_receipt(path)
                    if (receipt["attempt_id"] != str(event.attempt_id)
                            or receipt["invocation_id"] != str(event.invocation_id)
                            or receipt["tool"] != self.tool
                            or phase == "start" and receipt["status"] != "running"
                            or phase == "end" and (receipt["end_event"] != str(event.event_id)
                                                   or receipt["start_event"] != str(starts[event.attempt_id].event_id)
                                                   or receipt["run_id"] != str(parent.run_id)
                                                   or receipt["reason"] == "audit_failure")):
                        raise TraceFailure("Inconsistent notes audit")
                    if phase == "end" and event.outcome == "ok":
                        refs = receipt["refs"]
                        if (receipt["status"] != "retrieved" or receipt["reason"] != "verified"
                                or assignment is not None and (
                                    refs["assignment"] != assignment.receipt_sha256
                                    or refs["experiment_id"] != assignment.experiment_id)):
                            raise TraceFailure("Conflicting notes history")
                except (KeyError, ValueError, TypeError, OSError):
                    raise TraceFailure("Unreadable notes audit") from None
        start = Record(investigation_id=parent.investigation_id, run_id=parent.run_id,
                       agent_id=parent.agent_id, task_id=parent.task_id, parent_task_id=parent.task_id,
                       parent_invocation_id=parent.invocation_id, invocation_id=self.invocation,
                       attempt_id=self.attempt, input_ref=str(self.attempt), kind="tool",
                       tool_name=self.tool, timestamp=datetime.now(UTC), status="running")
        append(start)
        self.start = start
        self.links.update(start_event=str(start.event_id))

    def failed(self):
        self.write("end", "unavailable", "audit_failure")
        raise TraceFailure("Notes audit incomplete") from None

    def finish(self, status, reason):
        start = self.start
        if start:
            outcome = {"retrieved": "ok", "rejected": "invalid_input",
                       "unavailable": "technical_failure"}[status]
            try:
                _finish(start.model_copy(update={"output_ref": str(self.invocation)}),
                        self.started, outcome)
                version, events = self.scope(self.parent)
                end = events[-1]
                if (version != self.version or events[:-1] != self.events + (start,)
                        or end.attempt_id != self.attempt or end.invocation_id != self.invocation
                        or end.outcome != outcome or end.evidence):
                    raise TraceFailure("Inconsistent notes trace")
                self.links.update(end_event=str(end.event_id))
            except Exception:
                self.failed()
        try:
            if self._read_receipt(self.directory / f"t06-{self.attempt}-start.json") != self.opening:
                raise TraceFailure("Notes opening mismatch")
        except TraceFailure:
            self.failed()
        self.write("end", status, reason)
        receipt = f"t06-{self.attempt}-end.json"
        return dict(attempt_id=self.attempt, invocation_id=self.invocation, receipt=receipt,
                    start_event=start.event_id if start else None,
                    end_event=end.event_id if start else None)
