"""WP08C.3. Assemble one current simulation package without making a recommendation."""
import json
import re
from datetime import date
from hashlib import sha256
from typing import Literal

from pydantic import UUID4, ValidationError, model_validator

from backend import investigations as states, traceability as trace
from backend.contracts.common import Cents, ClaimID, Contract, EvidenceReference, Key, Text, Version
from backend.traceability.tools import PackageAudit
from .case_evidence import (AuthorizationFindings, CaseRequest, FrozenFacts, Retrieval, Stage,
                            get_case_evidence)
from .claims import get_claim
from .documents import Page, extract_pdf_text
from .rules import Rule, calculate_exposure, get_payer_rules
from .sources import resolve_source
from .structured import get_authorization
from .validation import Check, validate_recovery_option


class ClaimEvidence(Contract):
    claim_id: ClaimID
    rows: tuple[EvidenceReference, ...]
    frozen_source: FrozenFacts


class FinancialEvidence(Contract):
    currency: Literal["USD"]
    billed_cents: Cents | None
    expected_payment_cents: Cents
    paid_amount_cents: Cents
    saved_exposure_cents: Cents
    calculation_event_id: UUID4
    calculation_status: Literal["ok", "missing_input", "invalid_input"]
    recalculated_cents: Cents | None
    reconciled_cents: Cents | None


class StructuredRecord(Contract):
    source: EvidenceReference
    authorization_id: Key
    approval_status: Key
    effective_start: date
    effective_end: date


class AuthorizationEvidence(Contract):
    submitted_reference: Key | None
    records: tuple[StructuredRecord, ...]
    persisted: AuthorizationFindings | None
    coverage: Literal["pending", "unresolved", "no_indexed_correspondence", "verified_bound"]


class PolicyEvidence(Contract):
    rules: tuple[Rule, ...]
    policy_id: Key | None = None
    policy_version: Key | None = None
    original: EvidenceReference | None = None
    evaluated_option: Literal["mock_corrected_claim"] | None = None
    validation_status: Literal["supported", "unsupported", "clarification_required", "not_evaluated"]
    reason: Text
    references: tuple[Text, ...] = ()
    checks: tuple[Check, ...] = ()
    human_approval_required: Literal[True] = True


class Governance(Contract):
    investigation_id: UUID4
    run_id: UUID4
    state_version: Version
    evidence_version: Version
    stages: tuple[Stage, ...]
    sources: tuple[EvidenceReference, ...]
    limitations: tuple[Key, ...]
    simulation_only: Literal[True] = True


class EvidencePackage(Contract):
    claim: ClaimEvidence
    financial: FinancialEvidence
    authorization: AuthorizationEvidence
    policy: PolicyEvidence
    governance: Governance


class EventLink(Contract):
    tool: Key
    outcome: Key
    invocation_id: UUID4
    attempt_id: UUID4
    start: UUID4
    terminal: UUID4


class AssemblyResult(Contract):
    status: Literal["complete", "blocked", "rejected", "technical_failure"]
    reason: Key
    package: EvidencePackage | None = None
    attempt_id: UUID4
    events: tuple[EventLink, ...] = ()

    @model_validator(mode="after")
    def release(self):
        p = self.package
        if self.status in ("technical_failure", "rejected") and p:
            raise ValueError("Unsafe payload")
        if self.status == "complete" and (
                not p or p.financial.reconciled_cents is None
                or p.policy.validation_status != "supported" or not p.policy.original
                or not p.policy.policy_version or not p.policy.policy_id
                or not p.authorization.persisted or not p.authorization.persisted.applicable_id
                or p.authorization.coverage != "no_indexed_correspondence"):
            raise ValueError("Incomplete package")
        return self


class _Stop(Exception):
    pass


def _require(condition, reason, status="rejected"):
    if not condition:
        raise _Stop(status, reason)


def _read(audit, request, parent):
    result = get_case_evidence(request, parent=parent)
    audit.retrieval(result)
    if result.status not in ("complete", "blocked"):
        raise _Stop("technical_failure" if result.status == "technical_failure" else "rejected",
                    result.reason)
    _require(result.case, result.reason, "blocked")
    result = Retrieval.model_validate(result.model_dump())
    c = result.case
    _require((c.investigation_id, c.run_id, c.claim_id, c.state_version, c.evidence_version)
             == (request.investigation_id, parent.run_id, request.expected_claim_id,
                 request.expected_state_version, request.evidence_version), "wrong_binding")
    _require(c.stages and c.stages[-1].saved_version == c.state_version
             and c.stages[-1].evidence_version == c.evidence_version, "stage_mismatch")
    if result.status == "complete":
        a = c.authorization
        _require(c.stages[-1].agent_id == "A03" and c.stages[-1].evidence_status == "complete"
                 and not c.stages[-1].gaps and not c.stages[-1].conflicts
                 and a.sufficiency == "sufficient" and a.authorization_outcome == "valid"
                 and a.correspondence_checked and not a.pending_documents
                 and a.candidates and all(x.applicability == "valid" and x.authorization_id == a.applicable_id
                                          for x in a.candidates), "incomplete_assessment")
    return result


def _sources(audit, case):
    result = audit.step("get_claim", lambda: get_claim(case.claim_id))
    _require(result.status == "ok", "claim_unavailable", "technical_failure")
    c, facts = result.claim, case.frozen_source
    rows = tuple(r for r in case.evidence if r.table in ("claims", "patients", "encounters", "remittances"))
    keys = {r.table: r.source_id for r in rows}
    _require(len(rows) == len(keys) == 4 and keys.get("claims") == case.claim_id == c.claim_id
             and (result.evidence.table, result.evidence.primary_key, result.evidence.version)
             == ("claims", c.claim_id, "1.0") and c.encounter_id == keys["encounters"]
             and type(c.expected_payment_cents) is int and c.expected_payment_cents == case.expected_payment_cents
             and all(getattr(c, name) == getattr(facts, name) for name in (
                 "payer_id", "procedure_code", "facility_id", "service_date", "authorization_reference")),
             "claim_mismatch")
    records = []
    if case.authorization:
        lookup = audit.step("get_authorization", lambda: get_authorization(c.member_id, c.payer_id))
        _require(lookup.status in ("ok", "not_found"), "authorization_unavailable", "technical_failure")
        by_key = {m.record.auth_record_id: m for m in lookup.matches}
        candidates = [x for x in case.authorization.candidates if x.source.kind == "row"]
        _require(len(by_key) == len(lookup.matches) == len(candidates)
                 and bool(by_key) == (lookup.status == "ok")
                 and set(by_key) == {x.source.source_id for x in candidates}, "authorization_scope")
        for item in candidates:
            match = by_key[item.source.source_id]
            a, ref = match.record, match.evidence
            _require((ref.table, ref.primary_key, ref.version) == ("authorizations", a.auth_record_id, "1.0")
                     and item.source in case.evidence and a.authorization_id == item.authorization_id
                     and (a.member_id, a.payer_id) == (c.member_id, c.payer_id), "authorization_mismatch")
            if item.applicability == "valid":
                _require((a.plan_id, a.facility_id, a.procedure_code) ==
                         (facts.plan_id, facts.facility_id, facts.procedure_code), "applicability_mismatch")
            records.append(StructuredRecord(source=item.source, authorization_id=a.authorization_id,
                           approval_status=a.authorization_status, effective_start=date.fromisoformat(a.effective_start_date),
                           effective_end=date.fromisoformat(a.effective_end_date)))
    return rows, c.billed_amount_cents, tuple(records)


def _rules(audit, case):
    result = audit.step("get_payer_rules", get_payer_rules)
    _require(result.status == "ok", "rules_unavailable", "technical_failure")
    registry = json.loads(resolve_source("configuration/business_rules.json").read_text("utf-8"))
    _require(registry["version"] == "1.0" and registry["synthetic_only"] is True
             and registry["human_approval_required_for_mock_correction"] is True
             and registry["currency"] == case.currency
             and registry["policy_id"] == "POL-001"
             and re.fullmatch(r"DOC-[0-9]{3}", registry["policy_document_id"]), "policy_configuration")
    expected = tuple(Rule(**r, version=registry["version"]) for r in registry["rules"])
    identifiers = {r.id for r in expected}
    _require(result.rules == expected and len(identifiers) == len(expected)
             and all(r.source_id in identifiers for r in case.evidence if r.kind == "rule")
             and all(r.source_version == "1.0" for r in case.evidence), "rule_mismatch")
    return registry, result.rules


# DOC-005 V1.0 p.1, UTF-8 with LF including final whitespace, without form feed.
_POLICY_PAGE_SHA256 = "cfd234802445c8ddf34bfd94f5041d660521e1cb490efae451d421ae9b228211"


def _complete_policy_page(policy_id: str, ref: EvidenceReference) -> bool:
    return (policy_id == "POL-001" and ref.kind == "page" and ref.origin == "source"
            and ref.source_id == "DOC-005" and ref.source_version == "1.0"
            and ref.page_number == 1 and isinstance(ref.excerpt, str)
            and sha256(ref.excerpt.encode("utf-8")).hexdigest() == _POLICY_PAGE_SHA256)


def _policy_page(audit, registry, citation):
    doc, policy = registry["policy_document_id"], registry["policy_id"]
    _require(citation == f"{doc}.pdf p.1 {policy}", "citation_mismatch")
    extracted = audit.step("extract_pdf_text", lambda: extract_pdf_text(doc))
    _require(extracted.status == "ok" and extracted.pages, "policy_unavailable", "technical_failure")
    page = extracted.pages[0]
    _require(len(extracted.pages) == 1 and type(page) is Page
             and page.document_id == doc and type(page.page_number) is int
             and page.page_number == 1 and page.file_path == f"unstructured/{doc}.pdf", "policy_locator")
    lines = page.text.splitlines()
    headers = [line for line in lines if line.startswith("Policy ")]
    routes = [line for line in lines if line.startswith("Correction route ")]
    _require(len(headers) == len(routes) == 1, "policy_sections")
    header = re.fullmatch(rf"Policy {re.escape(policy)}, version (1\.0) \| Effective 2026-10-01", headers[0])
    _require(header and "A reviewer must approve any mock correction." in routes[0]
             and "No live claims may be submitted in this lab." in routes[0], "policy_text")
    original = EvidenceReference(kind="page", source_id=doc, source_version=header[1],
                                 page_number=page.page_number, excerpt=page.text)
    _require(_complete_policy_page(policy, original), "policy_text")
    return original


def _financial(case, billed, amount):
    _require(amount.currency == case.currency and (amount.status != "ok"
             or type(amount.potential_exposure_cents) is int), "invalid_financial_result")
    matched = amount.status == "ok" and amount.potential_exposure_cents == case.potential_exposure_cents
    return FinancialEvidence(currency=case.currency, billed_cents=billed,
        expected_payment_cents=case.expected_payment_cents, paid_amount_cents=case.paid_amount_cents,
        saved_exposure_cents=case.potential_exposure_cents, calculation_event_id=case.calculation_event_id,
        calculation_status=amount.status, recalculated_cents=amount.potential_exposure_cents,
        reconciled_cents=amount.potential_exposure_cents if matched else None)

def _recovery(audit, case, rows, records, registry):
    option = "mock_corrected_claim"
    result = audit.step("validate_recovery_option",
                        lambda: validate_recovery_option(case.claim_id, option), lambda _: rows)
    _require(result.human_approval_required is True, "approval_bypass")
    refs = result.sources
    expected = {f"{r.table}/{r.source_id}" for r in rows if r.table in ("claims", "remittances")}
    citations = [s for s in refs if ".pdf" in s]
    rules = {s for s in refs if re.fullmatch(r"BR[0-9]{2}", s)}
    _require(set(refs) - rules - set(citations) == expected and len(citations) <= 1
             and len(refs) == len(set(refs)), "recovery_scope")
    detail = result.validation
    if detail:
        rules.update(detail.rules)
        allowed = {(r.table, r.source_id) for r in case.evidence if r.kind == "row"}
        sources = {(t, key) for check in detail.checks
                   for t, key in re.findall(r"(\w+)/([\w-]+)", check.source)}
        _require(sources <= allowed, "foreign_validation")
    if result.status == "supported":
        _require(citations and detail and detail.status == "valid" and detail.checks
                 and all(x.status == "valid" for x in detail.checks)
                 and detail.authorization_id == case.authorization.applicable_id
                 and records and all(r.approval_status == "APPROVED" for r in records)
                 and sources == allowed - {("remittances", r.source_id) for r in rows if r.table == "remittances"}
                 and rules == {f"BR{i:02}" for i in range(1, 10)}, "unsupported_provenance")
        for record in records:
            checks = {x.field: x.reason for x in detail.checks
                      if x.source == f"authorizations/{record.source.source_id}"}
            dates = f"Inclusive check {record.effective_start} <= {case.frozen_source.service_date} <= {record.effective_end}"
            _require(checks.get("authorization_id") == record.authorization_id
                     and checks.get("validity") == dates and checks.get("approval") == record.approval_status,
                     "authorization_disagreement")
    page = _policy_page(audit, registry, citations[0]) if citations else None
    return rules, dict(validation_status=result.status, evaluated_option=option,
                       reason=result.reason, references=refs, checks=detail.checks if detail else (),
                       policy_id=registry["policy_id"] if page else None,
                       policy_version=page.source_version if page else None, original=page)


def _assemble(audit, request, parent):
    first = _read(audit, request, parent)
    case = first.case
    rows, billed, records = _sources(audit, case)
    registry, rules = _rules(audit, case)
    referenced = {r.source_id for r in case.evidence if r.kind == "rule"}
    amount = audit.step("calculate_exposure", lambda: calculate_exposure(
        case.expected_payment_cents, case.paid_amount_cents))
    financial = _financial(case, billed, amount)
    reason = first.reason
    if first.status == "complete":
        if case.coverage != "no_indexed_correspondence":
            reason = "reviewed_context_only"
        elif financial.reconciled_cents is None:
            reason = "financial_disagreement" if amount.status == "ok" else "financial_unavailable"
        else:
            _require(not case.authorization.review_binding and not any(
                r.kind == "page" or r.table == "document_index" for r in case.evidence),
                "unverified_correspondence")
            reason = None
    if reason:
        validation = dict(validation_status="not_evaluated", reason=reason)
    else:
        extra, validation = _recovery(audit, case, rows, records, registry)
        referenced.update(extra)
        if validation["validation_status"] != "supported":
            reason = validation["validation_status"]
    selected = tuple(r for r in rules if r.id in referenced)
    _require(len(selected) == len(referenced), "missing_rule")
    policy = PolicyEvidence(rules=selected, **validation)
    _require(_read(audit, request, parent) == first, "changed_evidence")

    def reconcile():
        limitations = ["a02_summary_only"]
        if billed is None:
            limitations.append("billed_unavailable")
        if reason:
            limitations.append(reason)
        if financial.reconciled_cents is None and reason not in ("financial_disagreement", "financial_unavailable"):
            limitations.append("financial_unreconciled")
        package = EvidencePackage(
            claim=ClaimEvidence(claim_id=case.claim_id, rows=rows, frozen_source=case.frozen_source),
            financial=financial,
            authorization=AuthorizationEvidence(submitted_reference=case.frozen_source.authorization_reference,
                records=records, persisted=case.authorization, coverage=case.coverage),
            policy=policy,
            governance=Governance(investigation_id=case.investigation_id, run_id=case.run_id,
                state_version=case.state_version, evidence_version=case.evidence_version,
                stages=case.stages, sources=case.evidence, limitations=tuple(limitations)))
        # Candidate findings and WP03 comparison reasons may contain a member key.
        safe = re.sub(r"MEM-[0-9]{4}", "[member omitted]", package.model_dump_json())
        return AssemblyResult(status="blocked" if reason else "complete", reason=reason or "verified",
                              package=EvidencePackage.model_validate_json(safe), attempt_id=audit.attempt)

    return audit.step("assemble_evidence_package", reconcile,
                      lambda _: case.evidence + ((policy.original,) if policy.original else ()))


def assemble_evidence_package(request: CaseRequest, *, parent: trace.Record) -> AssemblyResult:
    """Fresh sequential reads for one pinned case. No caller-supplied evidence or actions."""
    audit = PackageAudit()
    try:
        _require(type(request) is CaseRequest and type(parent) is trace.Record, "invalid_input")
        request = CaseRequest.model_validate(vars(request))
        _require(request.evidence_version is not None, "missing_evidence_pin")
        _require(parent.investigation_id == request.investigation_id and parent.agent_id == "A05"
                 and parent.kind in ("agent", "runtime") and parent.status == "running", "caller_scope")
        audit.bind(parent)
        result = _assemble(audit, request, parent)
    except _Stop as exc:
        result = AssemblyResult(status=exc.args[0], reason=exc.args[1], attempt_id=audit.attempt)
    except (ValidationError, states.NotFound, states.VersionConflict):
        result = AssemblyResult(status="rejected", reason="invalid_binding", attempt_id=audit.attempt)
    except Exception:
        result = AssemblyResult(status="technical_failure", reason="assembly_failed", attempt_id=audit.attempt)
    links = tuple(EventLink.model_validate_json(json.dumps(link)) for link in audit.links)
    audit.receipt(result.status, result.reason)
    return result.model_copy(update={"events": links})
