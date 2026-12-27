"""T04. Read a pinned V1.0 handoff. Only the audit boundary writes."""
from datetime import UTC, datetime
from time import monotonic_ns
from typing import Literal
from uuid import UUID, uuid4

from pydantic import UUID4, ValidationError, model_validator

from backend import investigations as states, traceability as trace
from backend.agents import a03_runtime, a04_runtime
from backend.contracts.a03 import AuthorizationCandidate, ReviewBinding
from backend.contracts.common import (Cents, ClaimID, Contract, EvidenceReference,
                                      EvidenceStatus, Key, Text, Version)
from backend.reviews import StaleReview
from backend.traceability.tools import finish_case_read, record_case_failure
from .claims import get_claim
from .structured import (find_documents, get_authorization, get_encounter,
                         get_patient, get_remittance)


class CaseRequest(Contract):
    investigation_id: UUID4
    expected_claim_id: ClaimID
    expected_state_version: Version
    evidence_version: Version | None = None
    a02_invocation_id: UUID4 | None = None
    a03_invocation_id: UUID4 | None = None
    a03_result_id: UUID4 | None = None


class Stage(Contract):
    agent_id: Literal["A02", "A03", "A04"]
    task_id: UUID4
    invocation_id: UUID4
    attempt_id: UUID4
    terminal_event_id: UUID4
    result_id: UUID4 | None
    input_version: Version
    saved_version: Version
    evidence_version: Version
    evidence_status: EvidenceStatus
    gaps: tuple[Text, ...]
    conflicts: tuple[Text, ...]


class FrozenFacts(Contract):
    adjudication_status: Key
    denial_category: Key | None
    authorization_reference: Key | None
    payer_id: Key
    plan_id: Key
    facility_id: Key
    procedure_code: Key
    service_date: Key


class AuthorizationFindings(Contract):
    authorization_outcome: Key
    sufficiency: Key
    suggested_next_step: Key
    correspondence_checked: bool
    pending_documents: tuple[Key, ...]
    candidates: tuple[AuthorizationCandidate, ...]
    applicable_id: Key | None
    review_binding: ReviewBinding | None


class CaseEvidence(Contract):
    investigation_id: UUID4
    run_id: UUID4
    claim_id: ClaimID
    state_version: Version
    evidence_version: Version
    stages: tuple[Stage, ...]
    evidence: tuple[EvidenceReference, ...]
    # Persisted amounts, never a reconstructed A02 decision.
    expected_payment_cents: Cents
    paid_amount_cents: Cents
    potential_exposure_cents: Cents
    currency: Literal["USD"] = "USD"
    calculation_event_id: UUID4
    frozen_source: FrozenFacts
    authorization: AuthorizationFindings | None
    coverage: Literal["no_indexed_correspondence", "pending", "verified_bound", "unresolved"]


class Retrieval(Contract):
    status: Literal["complete", "blocked", "invalid_input", "not_found",
                    "binding_mismatch", "stale", "technical_failure"]
    reason: Key
    case: CaseEvidence | None = None

    @model_validator(mode="after")
    def check_payload(self):
        if self.status == "complete" and (not self.case or not self.case.authorization
                                        or not self.case.authorization.applicable_id):
            raise ValueError("Missing complete handoff")
        if self.status not in ("complete", "blocked") and self.case is not None:
            raise ValueError("Failed retrieval cannot expose case evidence")
        return self


class _Reject(Exception):
    pass


def _require(condition, reason="source_mismatch", status="binding_mismatch"):
    if not condition:
        raise _Reject(status, reason)


def _review_guard(meta, binding):
    with states._transaction() as db:
        key = str(meta.investigation_id)
        _require(states._get(db, key) == meta, "state_changed", "stale")
        # Independent human requests need not advance the investigation version.
        request = db.execute("SELECT 1 FROM review_requests WHERE investigation_id=? LIMIT 1",
                             (key,)).fetchone()
        _require(not request, "review_activity", "stale")
        if db.execute("SELECT 1 FROM sqlite_schema WHERE name='document_requests'").fetchone():
            latest = db.execute("""SELECT request_id,version FROM document_requests
                                WHERE investigation_id=? ORDER BY seq DESC LIMIT 1""",
                                (key,)).fetchone()
            expected = (str(binding.request_id), meta.current_version - 1) if binding else None
            _require(latest == expected, "review_changed", "stale")


def _rows(lookup, table, field):
    _require(lookup.status in ("ok", "not_found"), "source_unavailable", "technical_failure")
    records = {}
    for match in lookup.matches:
        ref = match.evidence
        key = getattr(match.record, field)
        _require((ref.table, ref.primary_key, ref.version) == (table, key, "1.0")
                 and key not in records)
        records[key] = match.record
    _require(bool(records) == (lookup.status == "ok"))
    return records


def _financial(snapshot):
    lookup = get_claim(snapshot.claim_id)
    _require(lookup.status == "ok", "claim_unavailable", "technical_failure")
    c = lookup.claim
    _require(c.claim_id == snapshot.claim_id and lookup.evidence.primary_key == c.claim_id
             and lookup.evidence.table == "claims" and lookup.evidence.version == "1.0")
    patients = _rows(get_patient(c.member_id), "patients", "patient_id")
    encounters = _rows(get_encounter(c.encounter_id), "encounters", "encounter_id")
    payments = _rows(get_remittance(c.claim_id), "remittances", "remittance_id")
    _require(len(patients) == len(encounters) == len(payments) == 1)
    p, = patients.values()
    e, = encounters.values()
    r, = payments.values()
    _require(p.member_id == c.member_id and p.payer_id == c.payer_id == r.payer_id
             and e.patient_id == p.patient_id and r.claim_id == c.claim_id
             and all(getattr(e, f) == getattr(c, f) for f in
                     ("encounter_id", "procedure_code", "facility_id", "service_date")))
    context = {("claims", c.claim_id), ("patients", p.patient_id), ("encounters", e.encounter_id)}
    rules = {"BR03"} if r.adjudication_status == "PAID" else {"BR01", "BR02"}
    expected = context | {("remittances", r.remittance_id)} | {(None, k) for k in rules}
    _require({(x.table, x.source_id) for x in snapshot.evidence} == expected
             and len(snapshot.evidence) == len(expected)
             and all(x.source_version == "1.0" for x in snapshot.evidence))
    _require(type(c.expected_payment_cents) is int and type(r.paid_amount_cents) is int
             and c.expected_payment_cents == snapshot.expected_payment_cents
             and r.paid_amount_cents == snapshot.paid_amount_cents
             and snapshot.potential_exposure_cents is not None)
    facts = FrozenFacts(adjudication_status=r.adjudication_status, denial_category=r.denial_category,
                        authorization_reference=c.authorization_reference, payer_id=c.payer_id,
                        plan_id=p.plan_id, facility_id=c.facility_id, procedure_code=c.procedure_code,
                        service_date=c.service_date)
    return facts, c.member_id, context


def _check_row_calls(calls, refs, tables):
    """Tie each lookup to its own rows, including genuine empty lookups."""
    for name, table in tables.items():
        expected = {r for r in refs if r.table == table}
        matches = [e for e in calls if e.tool_name == name]
        _require(len(matches) == 1 and matches[0].outcome == ("ok" if expected else "not_found")
                 and len(matches[0].evidence) == len(expected)
                 and set(matches[0].evidence) == expected, "row_trace_mismatch")


_CONTEXT = {"get_claim": "claims", "get_patient": "patients", "get_encounter": "encounters"}


def _lineage(meta, state, events):
    ids = state.task_ids
    _require(ids, "missing_a02", "blocked")
    _require(len(ids) in (1, 2, 4) and len(set(ids)) == len(ids), "unsupported_lineage")
    _require(all(e.task_id in ids for e in events if e.agent_id in ("A02", "A03", "A04")),
             "unreconciled_execution")
    version = state.investigation_version - len(ids)
    _require(version > 0, "unsupported_lineage")
    before = states.get_state(meta.investigation_id, version)
    _require(not before.task_ids and not before.evidence and not before.gaps and not before.conflicts,
             "unverified_predecessor")
    chain = []
    parent = None
    last = -1
    for task, agent in zip(ids, ("A02", "A03", "A04", "A03")):
        version += 1
        after = states.get_state(meta.investigation_id, version)
        _require(before.status in ("pending", "running", "blocked")
                 and before.review_status == "none" and not any((before.checkpoint_id,
                     before.recommendation_version, before.decision_id))
                 and after.task_ids == before.task_ids + (task,)
                 and after.evidence_version == before.evidence_version + 1, "version_chain")
        pairs = [(i, e) for i, e in enumerate(events) if e.task_id == task and e.kind == "agent"]
        _require(len(pairs) == 2, "incomplete_trace")
        (first, start), (end, terminal) = pairs
        _require(first > last and start.status == "running" and terminal.status == "succeeded"
                 and start.attempt_id == terminal.attempt_id
                 and start.invocation_id == terminal.invocation_id
                 and all(e.agent_id == agent and e.investigation_id == meta.investigation_id
                         and e.run_id == meta.run_id and e.parent_invocation_id == (parent.invocation_id if parent else None)
                         and e.parent_task_id == (parent.task_id if parent else None)
                         for _, e in pairs), "invocation_chain")
        tools = [e for e in events if e.task_id == task and e.kind == "tool"]
        starts = {e.attempt_id for e in tools if e.status == "running"}
        ends = [e for e in tools if e.status == "succeeded"]
        _require(len(tools) == 2 * len(starts) == 2 * len(ends)
                 and starts == {e.attempt_id for e in ends}
                 and all(e in events[first+1:end] and e.agent_id == agent
                         and e.parent_task_id == task and e.run_id == meta.run_id
                         and e.investigation_id == meta.investigation_id for e in tools), "incomplete_trace")
        if agent != "A04":
            direct = [e for e in ends if e.parent_invocation_id == terminal.invocation_id]
            required = ({"get_claim", "get_patient", "get_encounter", "get_remittance",
                         "calculate_exposure", "get_payer_rules"} if agent == "A02"
                        else {"validate_authorization", "get_payer_rules"})
            _require(required <= {e.tool_name for e in direct}
                     and all(e.outcome == "ok" for e in direct if e.tool_name in required
                             and e.tool_name != "validate_authorization"), "incomplete_trace")
            if agent == "A02":
                _check_row_calls(direct, after.evidence, _CONTEXT | {"get_remittance": "remittances"})
                _require(len(direct) == len(ends) and len([e for e in direct
                         if e.tool_name == "calculate_exposure"]) == 1
                         and terminal.evidence == after.evidence and terminal.output_ref is None
                         and after.evidence_status == "complete" and after.status == "running"
                         and {r for e in direct for r in e.evidence} == set(after.evidence),
                         "a02_mismatch")
            else:
                _require(terminal.output_ref, "missing_a03")
        else:
            _require(after.evidence == before.evidence and after.status == "blocked"
                     and after.gaps[:len(before.gaps)] == before.gaps
                     and start.input_ref == parent.output_ref, "document_predecessor")
        stage = Stage(agent_id=agent, task_id=task, invocation_id=terminal.invocation_id,
                      attempt_id=terminal.attempt_id, terminal_event_id=terminal.event_id,
                      result_id=UUID(terminal.output_ref) if terminal.output_ref else None,
                      input_version=version-1, saved_version=version, evidence_version=after.evidence_version,
                      evidence_status=after.evidence_status, gaps=after.gaps, conflicts=after.conflicts)
        chain.append((stage, after, ends))
        before, parent, last = after, terminal, end
    return chain


def _assessment(meta, chain, index, events, context, auth, docs):
    stage, saved, tools = chain[index]
    prior = chain[index-1][1]
    detail = a03_runtime.get_result(meta.investigation_id, version=stage.saved_version,
                                   invocation_id=stage.invocation_id, result_id=stage.result_id,
                                   historical=stage.saved_version != meta.current_version)
    end = next(e for e in events if e.event_id == stage.terminal_event_id)
    safe = tuple(r.model_copy(update={"excerpt": "[omitted]"}) if r.kind == "page" else r
                 for r in detail.evidence)
    validations = [e for e in tools if e.tool_name == "validate_authorization"]
    _require(len(validations) == 1 and validations[0].outcome == detail.authorization_outcome
             and detail.parent_invocation_id == end.parent_invocation_id and safe == end.evidence
             and saved.evidence == tuple(dict.fromkeys(prior.evidence + detail.evidence))
             and saved.status == ("running" if detail.sufficiency == "sufficient" else "blocked")
             and (saved.gaps, saved.conflicts, saved.evidence_status)
             == (detail.gaps, detail.conflicts, detail.evidence_status), "a03_mismatch")
    expected = context | {("authorizations", k) for k in auth} | {("document_index", k) for k in docs}
    expected |= {(None, k) for k in ("BR04", "BR05", "BR06", "BR08")}
    nested = [e for e in tools if e.parent_invocation_id == validations[0].invocation_id]
    _check_row_calls(nested, detail.evidence, _CONTEXT | {
        "get_authorization": "authorizations", "find_documents": "document_index"})
    _require(all(e.parent_invocation_id in (stage.invocation_id, validations[0].invocation_id)
                     for e in tools)
             and {r for r in detail.evidence if r.kind != "page"}
             <= {r for e in tools for r in e.evidence}
             and {r for r in safe if r.kind == "page"}
             == {r for e in nested if e.tool_name == "extract_pdf_text" and e.outcome == "ok"
                 for r in e.evidence if r.kind == "page"}, "incomplete_trace")
    _require({(r.table, r.source_id) for r in detail.evidence if r.kind != "page"} == expected
             and all(r.source_version == "1.0" and r.origin == "source" for r in detail.evidence))
    rows = [c for c in detail.candidates if c.source.kind == "row"]
    pages = [c for c in detail.candidates if c.source.kind == "page"]
    _require(len(rows) == len(auth) and {c.source.source_id for c in rows} == set(auth)
             and all(c.authorization_id == auth[c.source.source_id].authorization_id for c in rows)
             and all(c.source in detail.evidence for c in detail.candidates)
             and {c.source for c in pages} == {r for r in detail.evidence if r.kind == "page"}
             and set(detail.pending_documents) | {c.source.source_id for c in pages} == set(docs)
             and detail.correspondence_checked, "coverage_mismatch")
    if index == 1:
        _require(not pages and not detail.review_binding, "unverified_pages")
    return detail


def _read(request, meta, events):
    key = meta.investigation_id
    state = states.get_state(key)
    _require(meta.active and state.investigation_version == meta.current_version
             == request.expected_state_version and state.review_status == "none"
             and not any((state.checkpoint_id, state.decision_id, state.recommendation_version))
             and request.evidence_version in (None, state.evidence_version), "stale_state", "stale")
    chain = _lineage(meta, state, events)
    first, snapshot, tools = chain[0]
    last = chain[-1][0]
    _require(request.a02_invocation_id in (None, first.invocation_id)
             and request.a03_invocation_id in (None, last.invocation_id if last.agent_id == "A03" else None)
             and request.a03_result_id in (None, last.result_id), "upstream_pin")
    amounts = ("expected_payment_cents", "paid_amount_cents", "potential_exposure_cents")
    _require(all(getattr(s, k) == getattr(snapshot, k) for _, s, _ in chain for k in amounts))
    facts, member, context = _financial(snapshot)
    calculation, = [e for e in tools if e.tool_name == "calculate_exposure"]
    reason = "missing_a03"
    authorization = binding = None
    coverage = "unresolved"
    if (facts.adjudication_status != "DENIED" or facts.denial_category != "AUTHORIZATION"
            or facts.authorization_reference is not None):
        _require(len(chain) == 1, "wrong_route", "blocked")
        reason = "wrong_route"
    elif len(chain) > 1:
        auth = _rows(get_authorization(member, facts.payer_id), "authorizations", "auth_record_id")
        docs = _rows(find_documents(member, facts.payer_id), "document_index", "document_id")
        _require(all((r.member_id, r.payer_id) == (member, facts.payer_id)
                     for r in (*auth.values(), *docs.values())))
        detail = _assessment(meta, chain, 1, events, context, auth, docs)
        coverage = "pending" if docs else "no_indexed_correspondence"
        if len(chain) == 4:
            _require(docs and detail.pending_documents and not detail.conflicts
                     and detail.suggested_next_step == "A04", "invalid_predecessor")
            detail = _assessment(meta, chain, 3, events, context, auth, docs)
            _require(detail.review_binding is not None, "missing_review", "blocked")
            binding = a04_runtime.get_review_binding(key, version=last.saved_version,
                                                    invocation_id=last.invocation_id,
                                                    result_id=last.result_id)
            doc_stage = chain[2][0]
            _require(binding == detail.review_binding and binding.invocation_id == doc_stage.invocation_id
                     and binding.result_id == doc_stage.result_id
                     and binding.evidence_version == doc_stage.evidence_version, "review_changed", "stale")
            coverage = "verified_bound"
        ready = detail.sufficiency == "sufficient" and not state.gaps and not state.conflicts
        if ready:
            _require(all(a.plan_id == facts.plan_id and a.facility_id == facts.facility_id
                         and a.procedure_code == facts.procedure_code
                         and a.authorization_status == "APPROVED" for a in auth.values()))
        reason = ("verified_chain" if ready else "conflicting_evidence" if state.conflicts
                  else "unresolved_review" if docs else "insufficient_evidence")
        authorization = AuthorizationFindings(
            authorization_outcome=detail.authorization_outcome, sufficiency=detail.sufficiency,
            suggested_next_step=detail.suggested_next_step, correspondence_checked=detail.correspondence_checked,
            pending_documents=detail.pending_documents, candidates=detail.candidates,
            applicable_id=detail.candidates[0].authorization_id if ready else None, review_binding=binding)
    _review_guard(meta, binding)
    case = CaseEvidence(investigation_id=key, claim_id=meta.claim_id, run_id=meta.run_id,
                        state_version=meta.current_version, evidence_version=state.evidence_version,
                        stages=tuple(item[0] for item in chain), evidence=state.evidence,
                        calculation_event_id=calculation.event_id, frozen_source=facts,
                        authorization=authorization, coverage=coverage,
                        **{k: getattr(snapshot, k) for k in amounts})
    return Retrieval(status="complete" if reason == "verified_chain" else "blocked", reason=reason, case=case)


def get_case_evidence(request: CaseRequest, *, parent: trace.Record) -> Retrieval:
    """Require an already recorded, open A05 caller scope. No automatic retries."""
    attempt, started = uuid4(), monotonic_ns()
    start = None
    try:
        _require(type(request) is CaseRequest and type(parent) is trace.Record,
                 "invalid_request", "invalid_input")
        request = CaseRequest.model_validate(vars(request))
        meta = states.get_investigation(request.investigation_id)
        _require(meta.claim_id == request.expected_claim_id and parent.investigation_id == meta.investigation_id
                 and parent.run_id == meta.run_id and parent.agent_id == "A05"
                 and parent.kind in ("runtime", "agent") and parent.status == "running", "caller_scope")
        events = trace.timeline(meta.investigation_id, meta.run_id)
        _require([e for e in events if e.invocation_id == parent.invocation_id] == [parent],
                 "unbound_parent")
        event = trace.Record(investigation_id=meta.investigation_id, run_id=meta.run_id,
                             task_id=parent.task_id, parent_task_id=parent.task_id,
                             parent_invocation_id=parent.invocation_id, invocation_id=uuid4(),
                             attempt_id=attempt, agent_id="A05", kind="tool",
                             tool_name="get_case_evidence", status="running", timestamp=datetime.now(UTC))
        trace.append(event)
        start = event
        _require({e.attempt_id for e in events if e.status == "running" and e != parent}
                 == {e.attempt_id for e in events if e.status != "running"}, "incomplete_trace")
        result = _read(request, meta, events)
        _require(trace.timeline(meta.investigation_id, meta.run_id) == events + (start,),
                 "trace_changed", "stale")
    except _Reject as exc:
        result = Retrieval(status=exc.args[0], reason=exc.args[1])
    except states.NotFound:
        result = Retrieval(status="binding_mismatch" if start else "not_found",
                           reason="missing_detail" if start else "unknown_investigation")
    except (states.VersionConflict, StaleReview):
        result = Retrieval(status="stale", reason="stale_binding")
    except a04_runtime.ClarificationRequired:
        result = Retrieval(status="blocked", reason="unresolved_review")
    except ValidationError:
        result = Retrieval(status="binding_mismatch" if start else "invalid_input", reason="invalid_contract")
    except Exception:
        # Never propagate source text or skip the terminal audit on reader failure.
        result = Retrieval(status="technical_failure", reason="retrieval_failed")
    if start:
        try:
            finish_case_read(start, started, result)
            return result
        except Exception:
            result = Retrieval(status="technical_failure", reason="audit_failed")
    record_case_failure(attempt, started, result.reason)
    return result
