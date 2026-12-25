"""Deterministic claim assessment messages. No tool execution or routing."""
from datetime import date
from typing import Annotated, Literal, Self

from pydantic import Field, model_validator

from .common import AgentResult, AgentTask, Cents, ClaimID, Key, Version


class A02Task(AgentTask):
    agent_id: Literal["A02"] = "A02"


class A02Result(AgentResult):
    """Nullable fields describe reported facts. A missing reference proves no absence."""
    agent_id: Literal["A02"] = "A02"
    claim_id: ClaimID
    investigation_version: Version
    patient_id: Annotated[str, Field(pattern=r"^PAT-[0-9]{3}$")] | None = None
    member_id: Annotated[str, Field(pattern=r"^MEM-[0-9]{4}$")] | None = None
    encounter_id: Annotated[str, Field(pattern=r"^ENC-[0-9]{4}$")] | None = None
    payer_id: Annotated[str, Field(pattern=r"^PAY-[0-9]{3}$")] | None = None
    plan_id: Annotated[str, Field(pattern=r"^PLAN-[0-9]{3}$")] | None = None
    facility_id: Annotated[str, Field(pattern=r"^FAC-[0-9]{3}$")] | None = None
    procedure_code: Key | None = None
    service_date: date | None = None
    authorization_reference: Key | None = None
    submission_status: Key | None = None
    adjudication_status: Key | None = None
    denial_category: Key | None = None
    billed_amount_cents: Cents | None = None
    business_outcome: Literal["authorization_investigation_warranted",
                              "authorization_investigation_not_warranted",
                              "undetermined", "claim_not_found"]
    suggested_next_step: Literal["investigate_authorization", "clarify_evidence",
                                 "stop", "retry_lookup"]

    @model_validator(mode="after")
    def check_support(self) -> Self:
        tables = set()
        for ref in self.evidence:
            if ref.kind == "rule":
                continue
            if ref.table not in {"claims", "patients", "encounters", "remittances"}:
                raise ValueError("Evidence outside A02 scope")
            if ref.table == "claims" and ref.source_id != self.claim_id:
                raise ValueError("Unrelated claim")
            tables.add(ref.table)

        claim_fields = (self.submission_status, self.billed_amount_cents,
                        self.expected_payment_cents, self.authorization_reference,
                        self.encounter_id, self.member_id, self.payer_id,
                        self.facility_id, self.procedure_code, self.service_date)
        if any(v is not None for v in claim_fields) and "claims" not in tables:
            raise ValueError("Claim fields require the claim row")
        if (self.patient_id or self.plan_id) and "patients" not in tables:
            raise ValueError("Patient context requires a patient row")
        if self.patient_id and not any(r.source_id == self.patient_id for r in self.evidence):
            raise ValueError("Missing matching patient reference")
        payment_fields = (self.adjudication_status, self.denial_category, self.paid_amount_cents)
        if any(v is not None for v in payment_fields) and "remittances" not in tables:
            raise ValueError("Adjudication requires remittance evidence")
        if self.potential_exposure_cents is not None and (
                self.expected_payment_cents is None or self.paid_amount_cents is None):
            raise ValueError("Exposure requires both amounts")
        return self
