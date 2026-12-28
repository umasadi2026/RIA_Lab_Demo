"""Standalone proposal only. No specialist dispatch, model or decision writes."""
from datetime import UTC, datetime
from hashlib import sha256
import json
from time import monotonic_ns
from typing import Literal
from uuid import UUID, uuid4

from pydantic import UUID4

from backend import investigations as states, traceability as trace
from backend.contracts.common import Contract, EvidenceReference, Text
from backend.contracts.a02 import A02Result
from backend.contracts.a03 import A03Result, STATEMENT_EFFECTS
from backend.contracts.a05 import A05Result
from backend.tools.evidence_package import _complete_policy_page
from backend.tools.supervisor import (
    Binding, SupervisorCase, get_agent_capabilities, get_case_state, get_investigation_policy,
)


class Proposal(Contract):
    objective: Literal["assess_claim", "assess_authorization", "assess_recovery"]
    case: Binding


class SupervisorDecision(Contract):
    next_action: Literal["propose", "verify_document", "clarify", "await_approval",
                         "stop", "escalate", "reject", "runtime_recheck"]
    target_agent: Literal["A02", "A03", "A04", "A05"] | None
    task_request: Proposal | None
    evidence_requirements: tuple[EvidenceReference, ...]
    rationale: Text
    disposition: Literal["proposed", "human_review", "blocked", "finished", "invalid"]


def approval_digest(case):
    # The approval decision is separate from the exact target it refers to.
    target = (case.result.model_dump_json(), case.state.investigation_version,
              case.state.evidence_version, case.policy_digest)
    return sha256(json.dumps(target).encode()).hexdigest()


def _verified_document(case):
    d, s = case.document, case.state
    b = d.binding
    originals = [r for r in s.evidence if r.kind == "page" and r.origin == "source"]
    pages = {r.source_id for r in originals}
    indexed = {r.source_id for r in s.evidence if r.table == "document_index"}
    return (d.current and d.original_pages_verified and d.restrictions_complete
            and s.review_status == "none" and s.status == "blocked"
            and b.evidence_version == s.evidence_version
            and pages == indexed == {r.document_id for r in b.statements}
            and len(originals) == 1 and originals[0].page_number == 1
            and sha256(originals[0].excerpt.encode()).hexdigest() == d.original_page_sha256
            # DOC-001 is the only preserved D29 verified successor.
            and pages == {"DOC-001"} and s.claim_id == "CLM-002"
            and all(r.origin == "source" for r in s.evidence)
            and all(any(e.kind == "page" and item.value in e.excerpt for e in s.evidence)
                    for item in b.statements)
            and len({r.decision_id for r in b.statements}) == 1
            and {(r.field, r.value) for r in b.statements} == set(STATEMENT_EFFECTS))


def _approval_matches(case):
    a, r, s = case.approval, case.result, case.state
    return (a is not None and s.review_status == "approved" and a.decision_id == s.decision_id
            and a.result_id == r.result_id and a.recommendation_version == r.recommendation_version
            and a.evidence_version == s.evidence_version and a.target_digest == approval_digest(case))


def _route(c, threshold):
    s, r = c.state, c.result
    if s.status == "failed" or (r and r.status in ("failed", "cancelled")):
        return "escalate", None, "Specialist unavailable or failed. Preserve the failure."
    if not c.active or s.status in ("succeeded", "cancelled") or c.duplicate_start:
        return "stop", None, "Closed case or duplicate start (BR03)."
    if c.repeated_task or min(c.tasks_left, c.retries_left, c.time_left_ms) == 0:
        return "escalate", None, "Exhausted allowance or unchanged repeated task."
    if s.review_status == "rejected":
        return "stop", None, "Recovery rejected. No preparation."
    if isinstance(r, A02Result) and r.adjudication_status == "PAID":
        return "stop", None, "Paid remittance (BR03)."
    if s.conflicts or (r and r.conflicts):
        return "clarify", None, "Preserve competing evidence for human clarification (BR06)."
    if s.review_status == "clarification_pending":
        return "clarify", None, "Await fresh evidence. Clarification cannot approve (BR08)."
    if any(ref.origin != "source" for ref in s.evidence):
        return "clarify", None, "Require original evidence verification (D26)."
    if c.new_case:
        return "propose", "A02", "Check claim eligibility and remittance (BR01–03)."
    if c.document:
        if _verified_document(c):
            return "propose", "A03", "Recheck applicability using verified original pages (D28)."
        return "clarify", None, "Original pages, restrictions or current verification missing."
    if isinstance(r, A02Result):
        if r.business_outcome == "authorization_investigation_not_warranted":
            return "stop", None, "No qualifying investigation (BR01–03)."
        if r.potential_exposure_cents is not None and r.potential_exposure_cents < threshold:
            return "stop", None, "Below configured potential exposure threshold (BR02)."
        if (r.status == "succeeded" and s.status == "running" and r.adjudication_status == "DENIED"
                and r.denial_category == "AUTHORIZATION" and r.potential_exposure_cents is not None
                and r.potential_exposure_cents == max(0, r.expected_payment_cents - r.paid_amount_cents)
                and (s.expected_payment_cents, s.paid_amount_cents) ==
                    (r.expected_payment_cents, r.paid_amount_cents)
                and s.potential_exposure_cents == r.potential_exposure_cents
                and s.evidence_status == r.evidence_status == "complete"
                and r.business_outcome == "authorization_investigation_warranted"
                and r.suggested_next_step == "investigate_authorization"):
            return "propose", "A03", "Investigate qualifying authorization denial (BR01–03)."
    if isinstance(r, A03Result):
        if r.pending_documents:
            return "verify_document", "A04", "Relevant correspondence needs original-page human verification (BR05)."
        if (s.status == "running" and s.evidence_status == "complete" and r.sufficiency == "sufficient"
                and {e for e in s.evidence if e.table == "authorizations"} ==
                    {a.source for a in r.candidates if a.source.table == "authorizations"}
                and any(a.source.table == "authorizations" for a in r.candidates)
                and not any(e.table == "document_index" or e.kind == "page" for e in s.evidence)):
            return "propose", "A05", "Assess recovery on complete structured evidence (BR04–05)."
    if isinstance(r, A05Result):
        if r.disposition in ("invalid_or_stale", "technical_failure"):
            return "reject", None, "Unusable assessment. Reload controlled evidence."
        if r.disposition in ("unsupported", "ineligible"):
            return "stop", None, "No supported correction."
        if r.disposition == "supported":
            if (s.status != "blocked" or s.evidence_status != "complete" or s.evidence != r.evidence
                    or not _complete_policy_page(r.policy_id, r.policy_reference)):
                return "reject", None, "Incomplete or stale recovery evidence."
            if s.review_status == "approval_pending" and not c.approval and not s.decision_id:
                return "await_approval", None, "Separate human recovery approval required (BR09)."
            if _approval_matches(c):
                return "runtime_recheck", None, "Future runtime must revalidate approval. No execution (F22)."
            return "reject", None, "Unbound recovery decision."
    return "clarify", None, "Insufficient or unverified evidence. Request clarification (BR08)."


def _decision(c, expected, threshold, capabilities):
    action, agent, why = _route(c, threshold)
    task = Proposal(objective=capabilities[agent], case=expected) if action == "propose" else None
    status = {"propose": "proposed", "stop": "finished", "reject": "invalid",
              "runtime_recheck": "blocked", "escalate": "blocked"}.get(action, "human_review")
    return SupervisorDecision(next_action=action, target_agent=agent, task_request=task,
                              evidence_requirements=c.state.evidence, rationale=why, disposition=status)


def _validate(c, expected, proposal, policy, caps):
    """Validate caller-supplied transitions independently of the producing invocation."""
    s, r = c.state, c.result
    p = SupervisorDecision.model_validate(proposal.model_dump(warnings=False))
    target = p.target_agent
    if p.task_request is not None:
        if (p.next_action != "propose" or target not in ("A02", "A03", "A05")
                or p.task_request.case != expected or p.task_request.objective != caps[target]
                or not c.active or c.duplicate_start or c.repeated_task or s.review_status != "none"
                or s.conflicts or s.decision_id or (r and r.status != "succeeded")
                or not min(c.tasks_left, c.time_left_ms, c.retries_left)):
            raise ValueError("forbidden_task")
        allowed = ((target == "A02" and c.new_case and s.status in ("pending", "running")
                    and not s.gaps and not s.evidence and not s.decision_id)
                   or (target == "A03" and ((isinstance(r, A02Result) and not s.gaps
                                            and r.adjudication_status == "DENIED"
                                            and r.denial_category == "AUTHORIZATION"
                                            and r.business_outcome == "authorization_investigation_warranted"
                                            and r.potential_exposure_cents is not None
                                            and r.potential_exposure_cents >= policy["min_exposure_cents"])
                                           or (c.document and _verified_document(c))))
                   or (target == "A05" and isinstance(r, A03Result) and r.correspondence_checked
                       and not r.pending_documents and not s.gaps and r.authorization_outcome == "valid"
                       and s.evidence_status == "complete" and r.sufficiency == "sufficient"
                       and all(e.kind != "page" and e.table != "document_index" for e in s.evidence)))
        if not allowed:
            raise ValueError("forbidden_transition")
    elif target is not None and (target != "A04" or p.next_action != "verify_document"):
        raise ValueError("unexpected_target")
    if p.next_action == "runtime_recheck" and not (isinstance(r, A05Result) and _approval_matches(c)):
        raise ValueError("approval_required")
    if p != _decision(c, expected, policy["min_exposure_cents"], caps):
        raise ValueError("decision_mismatch")


def validate_transition(case: SupervisorCase, expected: Binding, proposal: SupervisorDecision):
    c = get_case_state(case, expected)
    _validate(c, expected, proposal, get_investigation_policy(c.policy_digest), get_agent_capabilities())


def decide(case: SupervisorCase, expected: Binding):
    c = get_case_state(case, expected)
    policy = get_investigation_policy(c.policy_digest)
    decision = _decision(c, expected, policy["min_exposure_cents"], get_agent_capabilities())
    validate_transition(c, expected, decision)
    return decision


def run_supervisor(case: SupervisorCase, expected: Binding, *, attempt_id: UUID4,
                   requested: SupervisorDecision | None = None):
    """Audited offline entry. WP04 evaluation root must be explicitly selected."""
    root = states._evaluation_root.get()
    if (root is None or root.resolve() == states._RUNTIME.resolve()
            or root.is_symlink() or root.is_junction()):
        raise ValueError("disposable_store_required")
    if type(attempt_id) is not UUID or attempt_id.version != 4:
        raise ValueError("invalid_attempt")
    folder = root / str(attempt_id)
    folder.mkdir(exist_ok=False)
    start = trace.Record(investigation_id=expected.investigation_id, run_id=expected.run_id,
                         agent_id="A01", task_id=uuid4(), invocation_id=uuid4(),
                         attempt_id=attempt_id, kind="agent", status="running",
                         input_ref=str(uuid4()), timestamp=datetime.now(UTC))
    began = monotonic_ns()
    trace.append(start)

    def current():
        meta = states.get_investigation(expected.investigation_id)
        if (meta.run_id != expected.run_id or meta.active != case.active or
                states.get_state(expected.investigation_id) != case.state):
            raise ValueError("snapshot_changed")

    def finish(status, **fields):
        trace.append(start.model_copy(update=dict(event_id=uuid4(), timestamp=datetime.now(UTC),
                     status=status, duration_ms=(monotonic_ns()-began)//1_000_000, **fields)))

    def read(tool, *args):
        # The existing trace schema has a closed list of earlier tool names.
        # Keep these local projection receipts under the parent attempt.
        path = folder / tool.__name__
        tick = monotonic_ns()
        with path.open("x", encoding="utf-8") as log:
            print(datetime.now(UTC).isoformat(), "running", file=log, flush=True)
            status = "failed"
            try:
                result = tool(*args)
                status = "succeeded"
                return result
            finally:
                print(datetime.now(UTC).isoformat(), status, monotonic_ns()-tick, file=log)

    try:
        (folder/start.input_ref).write_bytes(case.model_dump_json().encode())
        (folder/"binding.json").write_text(expected.model_dump_json(), encoding="utf-8")
        if requested is not None:
            (folder/"requested.json").write_text(requested.model_dump_json(), encoding="utf-8")
        current()
        c = read(get_case_state, case, expected)
        caps = read(get_agent_capabilities)
        policy = read(get_investigation_policy, c.policy_digest)
        decision = requested if requested is not None else _decision(c, expected, policy["min_exposure_cents"], caps)
        _validate(c, expected, decision, policy, caps)
        output = str(uuid4())
        raw = decision.model_dump_json().encode()
        (folder/output).write_bytes(raw)
        (folder/"output.sha256").write_text(sha256(raw).hexdigest(), encoding="ascii")
        if sha256((folder/start.input_ref).read_bytes()).hexdigest() != expected.digest or (folder/output).read_bytes() != raw:
            raise ValueError("audit_mismatch")
        current()
    except Exception:
        finish("failed", error_code="execution_failed")
        raise
    finish("succeeded", output_ref=output, evidence=case.state.evidence)
    return decision
