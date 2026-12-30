"""Explicit A03 invocation. Snapshot and detail share a commit, trace writes do not."""
from dataclasses import dataclass
from datetime import UTC, datetime
from time import monotonic_ns
from uuid import UUID, uuid4

from backend import document_reviews as reviews, investigations as states, traceability as trace
from backend.traceability import store as trace_store
from backend.agents.a03 import investigate_authorization
from backend.contracts.a02 import A02Result
from backend.contracts.a03 import A03Result, A03Task, ReviewBinding
from backend.tools._instrument import _parent
from backend.tools.validation import ReviewedEvidence


@dataclass(frozen=True)
class Execution:
    run_id: UUID
    result: A03Result
    saved_version: int | None
    result_id: UUID | None


@dataclass(frozen=True)
class _Handoff:
    record: reviews.Record
    rows: tuple[ReviewedEvidence, ...]
    binding: ReviewBinding

    def check_result(self, result):
        expected = [(r.document_id, r.page_number, r.authorization_id) for r in self.rows]
        actual = [(c.source.source_id, c.source.page_number, c.authorization_id)
                  for c in result.candidates if c.source.kind == "page"]
        if (result.review_binding != self.binding or sorted(actual) != sorted(expected)
                or {e.source_id for e in result.evidence if e.table == "document_index"}
                != {r.document_id for r in self.rows}):
            raise reviews.StaleReview("Assessment does not cover the complete reviewed scope")


class IncompleteTrace(trace.TraceFailure):
    """A committed snapshot alone cannot establish successful completion."""
    def __init__(self, invocation_id, saved_version, result_id):
        self.invocation_id = invocation_id
        self.saved_version = saved_version
        self.result_id = result_id
        super().__init__("A03 terminal trace unavailable")


def initialize() -> None:
    """Add immutable detail storage after the WP04 stores are initialized."""
    with states._transaction(write=True) as db:
        db.execute("""CREATE TABLE IF NOT EXISTS a03_results (
            result_id TEXT PRIMARY KEY, investigation_id TEXT NOT NULL,
            version INTEGER NOT NULL, invocation_id TEXT NOT NULL UNIQUE,
            payload TEXT NOT NULL, UNIQUE(investigation_id, version),
            FOREIGN KEY(investigation_id, version) REFERENCES snapshots(investigation_id, version)
        ) STRICT""")
        for operation in ("UPDATE", "DELETE"):
            db.execute(f"""CREATE TRIGGER IF NOT EXISTS a03_no_{operation} BEFORE {operation}
                           ON a03_results BEGIN SELECT RAISE(ABORT, 'immutable result'); END""")


def get_result(investigation_id: UUID, *, version: int, invocation_id: UUID,
               result_id: UUID, historical: bool = False) -> A03Result:
    """Assessment detail only. Governed consumers must use a04_runtime.get_review_binding."""
    with states._transaction(operation="a03_detail") as db:
        return _get_result(db, investigation_id, version=version, invocation_id=invocation_id,
                           result_id=result_id, historical=historical)


def _get_result(db, investigation_id, *, version, invocation_id, result_id, historical):
    key = states._key(investigation_id)
    meta = states._get(db, key)
    if historical is not True and version != meta.current_version:
        raise states.VersionConflict("Stale A03 reference")
    row = db.execute("""SELECT payload FROM a03_results WHERE investigation_id=?
                      AND version=? AND invocation_id=? AND result_id=?""",
                     (key, states._positive(version), states._key(invocation_id),
                      states._key(result_id))).fetchone()
    if not row:
        raise states.NotFound("No matching A03 result")
    state = states._snapshot(db, meta, version)
    result = A03Result.model_validate_json(row[0])
    if (result.investigation_id != investigation_id or result.claim_id != meta.claim_id
            or result.investigation_version + 1 != version or result.invocation_id != invocation_id
            or state.task_ids[-1:] != (result.task_id,) or result.status != "succeeded"
            or not set(result.evidence) <= set(state.evidence)):
        raise states.StorageError("Inconsistent A03 detail")
    events = trace_store._timeline(db, investigation_id, meta.run_id, invocation_id=invocation_id)
    if not events:
        raise IncompleteTrace(invocation_id, version, result_id)
    end = events[-1]
    if (end.status != "succeeded" or end.output_ref != str(result_id)
            or end.task_id != result.task_id or end.assessment != result.sufficiency):
        raise IncompleteTrace(invocation_id, version, result_id)
    return result


def _context(state, meta, task):
    if (not meta.active or state.status not in ("pending", "running", "blocked")
            or task.claim_id != state.claim_id or state.review_status != "none"
            or any((state.recommendation_version, state.checkpoint_id, state.decision_id))):
        raise ValueError("Expected matching active unreviewed investigation")
    events = trace.timeline(meta.investigation_id, meta.run_id)
    completed = {e.attempt_id for e in events if e.status != "running"}
    if any(e.attempt_id not in completed for e in events):
        raise trace.TraceFailure("Unreconciled execution")
    agents = {e.task_id: e for e in events if e.kind == "agent" and e.status == "succeeded"}
    if any(key not in agents for key in state.task_ids):
        raise ValueError("Unverified task history")
    if any(agents[key].agent_id == "A04" for key in state.task_ids):
        raise ValueError("Use governed document revalidation")
    if task.reviewed:
        with states._transaction() as db:
            if db.execute("SELECT 1 FROM sqlite_schema WHERE name='a04_results'").fetchone():
                raise ValueError("A04-enabled stores require a persisted document review")
    prior = task.upstream
    upstream_ids = [key for key in state.task_ids if agents[key].agent_id == "A02"]
    if prior:
        event = agents.get(prior.task_id)
        if (upstream_ids[-1:] != [prior.task_id] or event.invocation_id != prior.invocation_id
                or event.parent_invocation_id != prior.parent_invocation_id
                or prior.status != "succeeded" or prior.evidence_status != "complete"
                or prior.business_outcome != "authorization_investigation_warranted"
                or prior.suggested_next_step != "investigate_authorization"
                or prior.adjudication_status != "DENIED" or prior.denial_category != "AUTHORIZATION"):
            raise ValueError("Invalid A02 handoff")
        snapshot = states.get_state(meta.investigation_id, prior.investigation_version + 1)
        if (snapshot.task_ids[-1:] != (prior.task_id,) or event.evidence != prior.evidence
                or not set(prior.evidence) <= set(state.evidence)
                or any(getattr(state, f) != getattr(prior, f) for f in (
                    "expected_payment_cents", "paid_amount_cents", "potential_exposure_cents"))
                or any(getattr(snapshot, f) != getattr(prior, f) for f in (
                    "evidence", "evidence_status", "gaps", "conflicts", "expected_payment_cents",
                    "paid_amount_cents", "potential_exposure_cents"))):
            raise ValueError("Upstream snapshot mismatch")
    elif upstream_ids and agents[state.task_ids[-1]].agent_id == "A02":
        raise ValueError("Supply the actual upstream result")
    if state.task_ids:
        last = agents[state.task_ids[-1]]
        if last.agent_id == "A03":
            if not last.output_ref:
                raise trace.TraceFailure("Missing previous A03 result reference")
            previous = get_result(meta.investigation_id, version=state.investigation_version,
                                  invocation_id=last.invocation_id, result_id=UUID(last.output_ref))
            if not task.reviewed or not set(previous.evidence).issubset(state.evidence):
                raise ValueError("Expected explicit revalidation")
            return previous
        if last.agent_id != "A02":
            raise ValueError("Unexpected preceding agent")
    if state.gaps or state.conflicts:
        raise ValueError("Unresolved upstream findings")
    return None


def _successor(state, result):
    return state.model_copy(update=dict(
        investigation_version=state.investigation_version + 1,
        evidence_version=state.evidence_version + 1,
        task_ids=state.task_ids + (result.task_id,),
        status="running" if result.sufficiency == "sufficient" else "blocked",
        evidence=tuple(dict.fromkeys(state.evidence + result.evidence)),
        evidence_status=result.evidence_status, gaps=result.gaps, conflicts=result.conflicts))


def _save(state, result, previous, result_id, handoff):
    if previous and not set(previous.evidence) <= set(result.evidence):
        raise ValueError("Revalidation cannot discard prior evidence")
    updated = _successor(state, result)
    if handoff:
        prepared = reviews.prepare_documents(handoff.record.decision.request.candidate.task)
        if prepared.limitations or reviews._bindings(prepared) != handoff.record.sources:
            raise reviews.StaleReview("Sources changed during assessment")
    with states._saving_state(state.investigation_id, updated,
                              expected_version=state.investigation_version) as (db, saved):
        if handoff:
            # BEGIN IMMEDIATE already protects the staged snapshot and detail here.
            meta = states._get(db, str(state.investigation_id))
            if (states._snapshot(db, meta, state.investigation_version) != state
                    or reviews._bound_record(db, state, handoff.binding.request_id) != handoff.record):
                raise reviews.StaleReview("Review changed during assessment")
            handoff.check_result(result)
        db.execute("""INSERT INTO a03_results
                      (result_id, investigation_id, version, invocation_id, payload)
                      VALUES (?, ?, ?, ?, ?)""",
                   (str(result_id), str(saved.investigation_id), saved.investigation_version,
                    str(result.invocation_id), result.model_dump_json()))
    return saved.investigation_version


def run_a03(investigation_id: UUID, *, claim_id: str, expected_version: int,
            upstream: A02Result | None = None,
            reviewed: tuple[ReviewedEvidence, ...] = ()) -> Execution:
    """Explicit invocation only. No routing or automatic retries."""
    meta = states.get_investigation(investigation_id)
    state = states.get_state(investigation_id)
    if type(expected_version) is not int or expected_version != state.investigation_version:
        raise states.VersionConflict("Reload current investigation")
    if upstream is not None:
        if type(upstream) is not A02Result:
            raise TypeError("Expected A02Result")
        upstream = A02Result.model_validate(upstream.model_dump(warnings=False))
    task = A03Task(investigation_id=investigation_id, investigation_version=expected_version,
                   claim_id=claim_id, objective="Assess authorization evidence",
                   parent_invocation_id=upstream.invocation_id if upstream else None,
                   upstream=upstream, reviewed=reviewed)
    previous = _context(state, meta, task)
    if previous and not upstream:
        task = task.model_copy(update={"parent_invocation_id": previous.invocation_id})
    return _execute(meta, state, task, previous)


def _execute(meta, state, task, previous, *, handoff: _Handoff | None = None):
    """Shared execution after the invoking adapter validates its own predecessor."""
    investigation_id = meta.investigation_id
    upstream = task.upstream
    parent = upstream or previous
    review_id = handoff.binding.request_id if handoff else None
    if handoff and (task.reviewed != handoff.rows or task.parent_invocation_id != handoff.binding.invocation_id
                    or handoff.binding.evidence_version != state.evidence_version):
        raise reviews.StaleReview("Mismatched review input")
    start = trace.Record(investigation_id=investigation_id, run_id=meta.run_id, agent_id="A03",
                         task_id=task.task_id, invocation_id=task.invocation_id, attempt_id=uuid4(),
                         parent_invocation_id=task.parent_invocation_id,
                         input_ref=str(review_id) if review_id else None,
                         parent_task_id=parent.task_id if parent and not review_id else None,
                         kind="agent", status="running", timestamp=datetime.now(UTC))
    trace.append(start)
    started = monotonic_ns()
    saved = result_id = assessment = None
    status = "failed"
    evidence = ()
    try:
        token = _parent.set(start)
        try:
            raw = investigate_authorization(task)
        finally:
            _parent.reset(token)
        if type(raw) is not A03Result or raw.review_binding is not None:
            raise ValueError("Invalid A03 response")
        result = A03Result.model_validate(raw.model_dump(warnings=False))
        for key in ("investigation_id", "investigation_version", "claim_id", "agent_id",
                    "invocation_id", "parent_invocation_id", "task_id"):
            if getattr(task, key) != getattr(result, key):
                raise ValueError("A03 correlation mismatch")
        tools = [e for e in trace.timeline(investigation_id, meta.run_id)
                 if e.task_id == task.task_id and e.kind == "tool"]
        events = [e for e in tools if e.status != "running"]
        if {e.attempt_id for e in tools} != {e.attempt_id for e in events}:
            raise trace.TraceFailure("Unfinished A03 tool")
        if any(e.tool_name == "extract_pdf_text" and e.outcome != "ok" for e in events):
            # WP03 reports unsupported page text for both unreadable and unmatched pages.
            result = A03Result.model_validate(result.model_dump() | dict(
                status="failed", authorization_outcome="technical_failure",
                sufficiency="technical_failure", suggested_next_step="controlled_error",
                error_code="extraction_failed", summary="Document extraction failed."))
        if result.status == "succeeded":
            outcomes = {e.tool_name: e.outcome for e in events}
            if (outcomes.get("validate_authorization") != result.authorization_outcome
                    or outcomes.get("get_payer_rules") != "ok"
                    or any(e.status == "failed" for e in events)):
                raise trace.TraceFailure("Missing or unsuccessful A03 tool evidence")
            identifier = uuid4()
            if handoff:
                result = A03Result.model_validate(result.model_dump() | {"review_binding": handoff.binding})
            saved = _save(state, result, previous, identifier, handoff)
            result_id = identifier
        status, assessment, evidence = result.status, result.sufficiency, result.evidence
        return Execution(meta.run_id, result, saved, result_id)
    finally:
        end = start.model_copy(update=dict(
            event_id=uuid4(), timestamp=datetime.now(UTC), status=status, assessment=assessment,
            duration_ms=(monotonic_ns() - started) // 1_000_000, evidence=evidence,
            output_ref=str(result_id) if result_id else None,
            error_code="execution_failed" if status == "failed" else None))
        try:
            trace.append(end)
        except (trace.TraceFailure, ValueError) as exc:
            raise IncompleteTrace(task.invocation_id, saved, result_id) from exc
