"""Standalone A02 invocation. Each append and state save commits separately."""
from dataclasses import dataclass
from datetime import UTC, datetime
from time import monotonic_ns
from uuid import UUID, uuid4

from backend import investigations as states, traceability as trace
from backend.agents.a02 import investigate_claim
from backend.contracts.a02 import A02Result, A02Task
from backend.tools._instrument import _a02_parent


@dataclass(frozen=True)
class Execution:
    run_id: UUID
    result: A02Result
    saved_version: int | None


class TerminalFailure(trace.TraceFailure):
    """The A02 terminal event failed. Check saved_version before retrying."""
    def __init__(self, saved_version):
        self.saved_version = saved_version
        super().__init__("A02 terminal trace unavailable")


def _snapshot(state, result):
    # Only refresh the A02 findings of an unreviewed case. Older snapshots stay immutable.
    if not set(state.evidence).issubset(result.evidence):
        raise ValueError("A02 cannot replace unrelated or missing prior evidence")
    fields = ("evidence_status", "evidence", "gaps", "conflicts", "expected_payment_cents",
              "paid_amount_cents", "potential_exposure_cents")
    updates = {field: getattr(result, field) for field in fields}
    updates.update(investigation_version=state.investigation_version + 1,
                   evidence_version=state.evidence_version + 1,
                   task_ids=state.task_ids + (result.task_id,),
                   status="running" if result.status == "succeeded" and
                   result.evidence_status == "complete" else "blocked")
    return state.model_copy(update=updates)


def run_a02(investigation_id: UUID, *, expected_version: int) -> Execution:
    """Invoke once against an existing active case. Propagate rejected or failed writes."""
    meta = states.get_investigation(investigation_id)
    state = states.get_state(investigation_id)
    if type(expected_version) is not int or expected_version != state.investigation_version:
        raise states.VersionConflict("Reload the investigation")
    if (state.status not in ("pending", "running", "blocked") or state.review_status != "none"
            or state.recommendation_version is not None or state.checkpoint_id is not None
            or state.decision_id is not None):
        raise ValueError("Expected active unreviewed A02 scope")
    task = A02Task(investigation_id=investigation_id, investigation_version=expected_version,
                   claim_id=state.claim_id, objective="Assess claim and investigation eligibility")
    start = trace.Record(investigation_id=investigation_id, run_id=meta.run_id,
                         task_id=task.task_id, invocation_id=task.invocation_id,
                         attempt_id=uuid4(), agent_id="A02", kind="agent", status="running",
                         timestamp=datetime.now(UTC))
    trace.append(start)
    started = monotonic_ns()
    saved = None
    status = "failed"
    evidence = ()
    try:
        token = _a02_parent.set(start)
        try:
            raw = investigate_claim(task)
        finally:
            _a02_parent.reset(token)
        if type(raw) is not A02Result:
            raise ValueError("Invalid A02 response")
        result = A02Result.model_validate(raw.model_dump(warnings=False))
        for key in ("investigation_id", "investigation_version", "claim_id", "invocation_id",
                    "parent_invocation_id", "agent_id", "task_id"):
            if getattr(result, key) != getattr(task, key):
                raise ValueError("A02 correlation mismatch")
        evidence = result.evidence
        if result.status in ("succeeded", "blocked"):
            committed = states.save_state(investigation_id, _snapshot(state, result),
                                          expected_version=expected_version)
            saved = committed.investigation_version
        status = result.status
        return Execution(meta.run_id, result, saved)
    finally:
        end = start.model_copy(update={
            "event_id": uuid4(), "timestamp": datetime.now(UTC), "status": status,
            "duration_ms": (monotonic_ns() - started) // 1_000_000,
            "evidence": evidence, "error_code": "execution_failed" if status == "failed" else None,
        })
        try:
            trace.append(end)
        except (trace.TraceFailure, ValueError) as exc:
            raise TerminalFailure(saved) from exc
