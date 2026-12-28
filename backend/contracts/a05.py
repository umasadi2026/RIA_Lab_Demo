"""Standalone recovery assessment. No approval, persistence or execution capability."""
from typing import Annotated, Literal, Self

from pydantic import Field, StrictBool, UUID4, model_validator

from backend.tools.evidence_package import EventLink
from .common import AgentResult, AgentTask, Cents, ClaimID, Contract, EvidenceReference, Key, Version


class A05Task(AgentTask):
    agent_id: Literal["A05"] = "A05"
    objective: Literal["assess_recovery"] = "assess_recovery"
    task_id: UUID4
    invocation_id: UUID4
    evidence_version: Version

    @model_validator(mode="after")
    def distinct_ids(self) -> Self:
        if self.task_id in (self.invocation_id, self.parent_invocation_id):
            raise ValueError("Task and invocation references must differ")
        return self


class ProposedCorrection(Contract):
    claim_id: ClaimID
    field: Literal["claims.authorization_reference"]
    original_value: None
    proposed_value: Annotated[str, Field(pattern=r"^AUTH-[0-9]{4}$")]
    source: EvidenceReference

    @model_validator(mode="after")
    def approval_row(self) -> Self:
        if self.source.table != "authorizations" or self.source.source_version != "1.0":
            raise ValueError("Expected an original authorization row")
        return self


Disposition = Literal["supported", "unsupported", "clarification_required", "ineligible",
                      "invalid_or_stale", "technical_failure"]
# Execution status, review requirement and T05 disposition are separate constraints.
_OUTCOMES = {
    "supported": ("succeeded", "recovery_approval", "complete"),
    "unsupported": ("blocked", "none", "blocked"),
    "clarification_required": ("blocked", "evidence_clarification", "blocked"),
    "ineligible": ("blocked", "route_review", "blocked"),
    "invalid_or_stale": ("blocked", "reload", "rejected"),
    "technical_failure": ("failed", "controlled_error", "technical_failure"),
}


class A05Result(AgentResult):
    agent_id: Literal["A05"] = "A05"
    claim_id: ClaimID
    investigation_version: Version
    evidence_version: Version
    run_id: UUID4
    attempt_id: UUID4
    result_id: UUID4
    disposition: Disposition
    reason: Key
    assembly_status: Literal["complete", "blocked", "rejected", "technical_failure"] | None
    assembly_attempt_id: UUID4 | None
    events: tuple[EventLink, ...] = ()
    calculation_event_id: UUID4 | None = None
    billed_cents: Cents | None = None
    currency: Literal["USD"] = "USD"
    limitations: tuple[Key, ...] = ()
    policy_id: Literal["POL-001"] | None = None
    policy_reference: EvidenceReference | None = None
    review_requirement: Literal["recovery_approval", "evidence_clarification", "none",
                                "route_review", "reload", "controlled_error"]
    human_approval_required: StrictBool
    simulation_only: StrictBool
    execution_authorized: StrictBool
    proposed_action: Literal["mock_corrected_claim"] | None = None
    correction: ProposedCorrection | None = None
    recommendation_version: Version | None = None

    @model_validator(mode="after")
    def enforce_boundary(self) -> Self:
        status, review, assembly = _OUTCOMES[self.disposition]
        unsafe = self.disposition in ("technical_failure", "invalid_or_stale")
        if (not self.human_approval_required or not self.simulation_only or self.execution_authorized
                or (self.status, self.review_requirement) != (status, review)
                or bool(self.error_code) != (status == "failed")):
            raise ValueError("Inconsistent assessment or review boundary")
        if self.assembly_status is None:
            if not unsafe or self.assembly_attempt_id or self.events:
                raise ValueError("Unbound assembly")
        elif self.assembly_status != assembly or self.assembly_attempt_id is None:
            raise ValueError("Inconsistent T05 outcome")
        amounts = (self.expected_payment_cents, self.paid_amount_cents, self.potential_exposure_cents)
        if unsafe and (self.evidence_status != "missing" or self.evidence or self.gaps or self.conflicts
                       or self.limitations or self.calculation_event_id or self.policy_reference
                       or self.policy_id or any(x is not None for x in (*amounts, self.billed_cents))):
            raise ValueError("Invalid or failed attempts cannot release case facts")
        if self.potential_exposure_cents is not None and (None in amounts or not self.calculation_event_id):
            raise ValueError("Exposure requires known amounts and calculation provenance")
        if self.potential_exposure_cents is not None:
            if self.potential_exposure_cents != max(0, self.expected_payment_cents - self.paid_amount_cents):
                raise ValueError("Amounts do not reconcile")
        if any(r.origin != "source" or r.source_version != "1.0"
               or r.table == "claims" and r.source_id != self.claim_id for r in self.evidence):
            raise ValueError("Unverified or foreign evidence")
        page = self.policy_reference
        if bool(page) != bool(self.policy_id) or page and (
                page not in self.evidence or page.source_id != "DOC-005" or page.page_number != 1
                or not page.excerpt or page.excerpt == "[omitted]"):
            raise ValueError("Invalid policy citation")
        if self.disposition != "supported":
            if self.correction or self.proposed_action or self.recommendation_version:
                raise ValueError("Only supported assessments can propose changes")
            return self
        rows = [r for r in self.evidence if r.kind == "row"]
        rules = {r.source_id for r in self.evidence if r.kind == "rule"}
        if (not self.proposed_action or not self.correction or self.recommendation_version != 1
                or self.correction.claim_id != self.claim_id or self.correction.source not in rows
                or self.evidence_status != "complete" or not page or None in amounts
                or not self.potential_exposure_cents or len(rows) != 5
                or {r.table for r in rows} != {"claims", "encounters", "patients",
                                               "remittances", "authorizations"}
                or rules != {f"BR{i:02}" for i in range(1, 10)}
                or [r for r in self.evidence if r.kind == "page"] != [page]):
            raise ValueError("Incomplete or inconsistent correction proposal")
        if [(e.tool, e.outcome) for e in self.events] != [
                ("get_case_evidence", "complete"), ("get_claim", "ok"), ("get_authorization", "ok"),
                ("get_payer_rules", "ok"), ("calculate_exposure", "ok"),
                ("validate_recovery_option", "supported"), ("extract_pdf_text", "ok"),
                ("get_case_evidence", "complete"), ("assemble_evidence_package", "complete")]:
            raise ValueError("Missing assembly or calculation trace")
        return self
