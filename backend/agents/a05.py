"""Standalone assessment under an already recorded parent. Never saves or acts."""
from dataclasses import dataclass
from uuid import uuid4

from backend import investigations as states, traceability as trace
from backend.contracts.a05 import A05Result, A05Task, ProposedCorrection
from backend.contracts.common import EvidenceReference
from backend.tools.evidence_package import (
    AssemblyResult, CaseRequest, EvidencePackage, _complete_policy_page, assemble_evidence_package,
)


@dataclass(frozen=True, slots=True)
class _Assessment:
    result: A05Result
    package: EvidencePackage | None


def _require(condition):
    if not condition:
        raise ValueError("Inconsistent assembly")


def _current(task, parent):
    meta = states.get_investigation(task.investigation_id)
    state = states.get_state(task.investigation_id)
    if (meta.active and meta.run_id == parent.run_id and meta.claim_id == task.claim_id
            and meta.current_version == state.investigation_version == task.investigation_version
            and state.evidence_version == task.evidence_version and state.review_status == "none"
            and not (state.recommendation_version or state.checkpoint_id or state.decision_id)):
        return state
    return None


def _new_review(task):
    # Requests can arrive after T05's last read without advancing the state version.
    with states._transaction() as db:
        for table in ("review_requests", "document_requests"):
            if db.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name=?", (table,)).fetchone():
                if db.execute(f"SELECT 1 FROM {table} WHERE investigation_id=? LIMIT 1",
                              (str(task.investigation_id),)).fetchone():
                    return True
    return False


def _verify_links(parent, before, result):
    """Only consume the peer events just appended by this call."""
    events = trace.timeline(parent.investigation_id, parent.run_id)
    delta = events[len(before):]
    _require(events[:len(before)] == before and len(delta) == 2 * len(result.events))
    for link, start, end in zip(result.events, delta[::2], delta[1::2]):
        _require((link.start, link.terminal) == (start.event_id, end.event_id)
                 and start.status == "running" and end.status != "running")
        for e in (start, end):
            _require(e.kind == "tool" and e.agent_id == "A05" and e.tool_name == link.tool
                     and e.invocation_id == link.invocation_id and e.attempt_id == link.attempt_id
                     and e.parent_invocation_id == parent.invocation_id
                     and e.parent_task_id == e.task_id == parent.task_id)
        if link.tool != "get_case_evidence":
            _require(start.input_ref == str(result.attempt_id))
    if result.package:
        _require(result.events and result.events[-1].tool == "assemble_evidence_package"
                 and result.events[-1].outcome == result.status)
        if result.status == "complete":
            _require(all(e.status == "succeeded" for e in delta[1::2]))
            _require([e.outcome for e in delta[1::2]] ==
                     ["ok", "ok", "ok", "ok", "ok", "valid", "ok", "ok", "ok"])
        refs = result.package.governance.sources
        if result.package.policy.original:
            refs += (result.package.policy.original,)
        _require(delta[-1].evidence == tuple(
            r.model_copy(update={"excerpt": "[omitted]"}) if r.kind == "page" else r for r in refs))


def _facts(task, parent, state, before, p):
    g, f, policy = p.governance, p.financial, p.policy
    _require(g.investigation_id == task.investigation_id and g.run_id == parent.run_id
             and p.claim.claim_id == task.claim_id and g.state_version == task.investigation_version
             and g.evidence_version == task.evidence_version and g.sources == state.evidence
             and tuple(s.task_id for s in g.stages) == state.task_ids and g.stages
             and g.stages[-1].saved_version == g.state_version
             and g.stages[-1].evidence_version == g.evidence_version
             and policy.human_approval_required is True and g.simulation_only is True)
    for stage in g.stages:
        _require(any(e.event_id == stage.terminal_event_id and e.status == "succeeded"
                     and e.invocation_id == stage.invocation_id and e.task_id == stage.task_id
                     and e.attempt_id == stage.attempt_id and e.agent_id == stage.agent_id
                     and e.kind == "agent" for e in before))
    _require(any(e.event_id == f.calculation_event_id and e.tool_name == "calculate_exposure"
                 and e.task_id == g.stages[0].task_id and e.outcome == "ok" for e in before))
    _require((f.expected_payment_cents, f.paid_amount_cents, f.saved_exposure_cents)
             == (state.expected_payment_cents, state.paid_amount_cents, state.potential_exposure_cents))
    if f.reconciled_cents is not None:
        _require(f.calculation_status == "ok" and
                 f.reconciled_cents == f.recalculated_cents == f.saved_exposure_cents)
    _require(p.claim.rows == tuple(r for r in g.sources if r.table in
                                    ("claims", "patients", "encounters", "remittances"))
             and all(r.source in g.sources for r in p.authorization.records))
    rules = tuple(EvidenceReference(kind="rule", source_id=r.id, source_version=r.version)
                  for r in policy.rules)
    _require(all(r in rules for r in g.sources if r.kind == "rule"))
    refs = g.sources + rules + ((policy.original,) if policy.original else ())
    gaps = tuple(dict.fromkeys(item for stage in g.stages for item in stage.gaps))
    conflicts = tuple(dict.fromkeys(item for stage in g.stages for item in stage.conflicts))
    return dict(evidence=tuple(dict.fromkeys(refs)), gaps=gaps, conflicts=conflicts,
                limitations=g.limitations, policy_id=policy.policy_id, policy_reference=policy.original,
                billed_cents=f.billed_cents, expected_payment_cents=f.expected_payment_cents,
                paid_amount_cents=f.paid_amount_cents, potential_exposure_cents=f.reconciled_cents,
                calculation_event_id=f.calculation_event_id)


def _proposal(p):
    """Require agreement among T05's own findings, validation and cited record."""
    a, policy = p.authorization, p.policy
    finding = a.persisted
    record, = a.records
    candidate, = finding.candidates
    approval = record.authorization_id
    page = policy.original
    _require(p.claim.frozen_source.adjudication_status == "DENIED"
             and p.claim.frozen_source.denial_category == "AUTHORIZATION"
             and a.submitted_reference is None and p.claim.frozen_source.authorization_reference is None
             and a.coverage == "no_indexed_correspondence" and finding.review_binding is None
             and finding.correspondence_checked and not finding.pending_documents
             and finding.authorization_outcome == candidate.applicability == "valid"
             and finding.sufficiency == "sufficient" and record.approval_status == "APPROVED"
             and candidate.source == record.source and approval == finding.applicable_id == candidate.authorization_id
             and policy.validation_status == "supported" and policy.evaluated_option == "mock_corrected_claim"
             and policy.policy_id == "POL-001" and policy.policy_version == page.source_version == "1.0"
             and _complete_policy_page(policy.policy_id, page)
             and "A reviewer must approve any mock correction." in page.excerpt
             and f"{page.source_id}.pdf p.{page.page_number} {policy.policy_id}" in policy.references
             and all(check.status == "valid" for check in policy.checks)
             and any(check.field == "authorization_id" and check.reason == approval
                     and check.source == f"authorizations/{record.source.source_id}" for check in policy.checks))
    _require({ref for ref in policy.references if "/" in ref} ==
             {f"{r.table}/{r.source_id}" for r in p.claim.rows if r.table in ("claims", "remittances")})
    _require({r.id for r in policy.rules} == {f"BR{i:02}" for i in range(1, 10)}
             and len(policy.rules) == 9 and all(r.version == "1.0" for r in policy.rules))
    return ProposedCorrection(claim_id=p.claim.claim_id, field="claims.authorization_reference",
                              original_value=None, proposed_value=approval, source=record.source)


def _usd(cents):
    return f"${cents // 100:,}.{cents % 100:02}"


def _assess(context, task, parent, before, state, result):
    base = dict(context, assembly_status=result.status, assembly_attempt_id=result.attempt_id,
                events=result.events, reason=result.reason)
    if result.status == "rejected":
        return _stop(base, result.reason)
    if result.status == "technical_failure":
        return _stop(base, result.reason, failed=True)
    p = result.package
    facts = _facts(task, parent, state, before, p) if p else {}
    if result.status == "blocked":
        disposition, review = "clarification_required", "evidence_clarification"
        summary = "Evidence requires clarification. No correction proposed."
        if result.reason == "wrong_route":
            disposition, review = "ineligible", "route_review"
            summary = "This claim is outside the recovery route. No correction proposed."
        elif p and p.policy.validation_status == "unsupported":
            disposition, review = "unsupported", "none"
            summary = "The configured correction is unsupported. No action proposed."
        elif result.reason == "reviewed_context_only":
            summary = "Reviewed correspondence supplies context only. Recovery validation remains blocked."
        quality = "conflicting" if facts.get("conflicts") else "incomplete" if p else "missing"
        return A05Result(**base, **facts, status="blocked", evidence_status=quality,
                         disposition=disposition, review_requirement=review, summary=summary)
    _require(p and result.reason == "verified" and state.evidence_status == "complete"
             and p.governance.stages[-1].agent_id == "A03"
             and p.governance.stages[-1].evidence_status == "complete")
    change = _proposal(p)
    f = p.financial
    summary = (f"{task.claim_id} was denied for authorization with a blank authorization reference. "
               f"Expected reimbursement was {_usd(f.expected_payment_cents)} and payment was "
               f"{_usd(f.paid_amount_cents)}, leaving {_usd(f.reconciled_cents)} in potential exposure. "
               f"Applicable approval {change.proposed_value} supports adding that reference to a mock "
               "corrected claim under BR07 and POL-001 (DOC-005, page 1). BR09 requires human approval "
               "before mock preparation. No submission has been made. Payment is not guaranteed.")
    return A05Result(**base, **facts, status="succeeded", evidence_status="complete",
                     disposition="supported", review_requirement="recovery_approval",
                     proposed_action="mock_corrected_claim", correction=change,
                     recommendation_version=1, summary=summary)


def _stop(context, reason, failed=False):
    return A05Result(**(context | dict(reason=reason)), status="failed" if failed else "blocked",
                     error_code="execution_failed" if failed else None, evidence_status="missing",
                     disposition="technical_failure" if failed else "invalid_or_stale",
                     review_requirement="controlled_error" if failed else "reload",
                     summary="Assessment unavailable." if failed else "Reload the verified case before assessment.")


def assess_recovery(task: A05Task, *, parent: trace.Record) -> A05Result:
    """Requires a trusted, recorded open A05 invocation. The adapter owns its lifecycle."""
    return _assess_with_evidence(task, parent=parent).result


def _assess_with_evidence(task: A05Task, *, parent: trace.Record) -> _Assessment:
    """Keep only the validated package consumed by this assessment, if released."""
    if type(task) is not A05Task or type(parent) is not trace.Record:
        raise ValueError("Expected a typed task and execution record")
    task = A05Task.model_validate(vars(task))
    parent = trace.Record.model_validate(vars(parent))
    context = dict(agent_id="A05", investigation_id=task.investigation_id, claim_id=task.claim_id,
                   run_id=parent.run_id, task_id=task.task_id, invocation_id=task.invocation_id,
                   parent_invocation_id=task.parent_invocation_id, attempt_id=parent.attempt_id,
                   result_id=uuid4(), investigation_version=task.investigation_version,
                   evidence_version=task.evidence_version, assembly_status=None, assembly_attempt_id=None,
                   human_approval_required=True, simulation_only=True, execution_authorized=False)
    try:
        if (parent.kind not in ("agent", "runtime") or parent.agent_id != "A05"
                or parent.status != "running" or parent.investigation_id != task.investigation_id
                or parent.task_id != task.task_id or parent.invocation_id != task.invocation_id
                or parent.parent_invocation_id != task.parent_invocation_id):
            return _Assessment(_stop(context, "invalid_parent"), None)
        state = _current(task, parent)
        if state is None:
            return _Assessment(_stop(context, "stale_binding"), None)
        before = trace.timeline(task.investigation_id, parent.run_id)
        if [e for e in before if e.invocation_id == task.invocation_id] != [parent]:
            return _Assessment(_stop(context, "unbound_parent"), None)
        request = CaseRequest(investigation_id=task.investigation_id, expected_claim_id=task.claim_id,
                              expected_state_version=task.investigation_version,
                              evidence_version=task.evidence_version)
        raw = assemble_evidence_package(request, parent=parent)
        _require(type(raw) is AssemblyResult)
        result = AssemblyResult.model_validate_json(raw.model_dump_json(warnings=False))
        _require(result == raw)
        _verify_links(parent, before, result)
        if _current(task, parent) != state or result.status == "complete" and _new_review(task):
            return _Assessment(_stop(context, "state_changed"), None)
        assessment = _assess(context, task, parent, before, state, result)
        # AssemblyResult forbids payloads on rejection/failure. Recheck at release
        # because state or a pending review can change while deriving the result.
        if result.package and (_current(task, parent) != state
                               or result.status == "complete" and _new_review(task)):
            return _Assessment(_stop(context, "state_changed"), None)
        return _Assessment(assessment, result.package)
    except states.NotFound:
        return _Assessment(_stop(context, "unknown_investigation"), None)
    except (trace.TraceFailure, states.StorageError):
        return _Assessment(_stop(context, "audit_or_storage_failure", failed=True), None)
    except Exception:
        return _Assessment(_stop(context, "invalid_or_unavailable_assembly", failed=True), None)
