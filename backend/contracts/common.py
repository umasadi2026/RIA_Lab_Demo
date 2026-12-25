"""Versioned, closed data shapes for transport across component boundaries."""
import re
from datetime import UTC
from typing import Annotated, Literal, Self
from uuid import uuid4

from pydantic import (
    AfterValidator, AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints,
    UUID4, model_validator,
)

Text = Annotated[str, StringConstraints(min_length=1, max_length=2048, pattern=r"\S")]
Key = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")]
ClaimID = Annotated[str, StringConstraints(pattern=r"^CLM-[0-9]{3}$")]
Version = Annotated[int, Field(gt=0)]
Cents = Annotated[int, Field(ge=0)]
Timestamp = Annotated[AwareDatetime, AfterValidator(lambda t: t.astimezone(UTC))]
Agent = Literal["A01", "A02", "A03", "A04", "A05"]
Status = Literal["pending", "running", "succeeded", "failed", "blocked", "cancelled"]
EvidenceStatus = Literal["missing", "incomplete", "conflicting", "complete"]


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True, allow_inf_nan=False)
    schema_version: Literal["1.0"] = "1.0"


class EvidenceReference(Contract):
    """A locator is not a finding. Model extractions remain unverified."""
    kind: Literal["row", "page", "rule"]
    source_version: Key
    source_id: Key
    table: Literal["patients", "encounters", "claims", "remittances",
                   "authorizations", "document_index"] | None = None
    page_number: Version | None = None
    excerpt: Text | None = None
    origin: Literal["source", "model_extracted"] = "source"

    @model_validator(mode="after")
    def check_locator(self) -> Self:
        if self.kind == "page":
            if not self.page_number or not self.excerpt or self.table is not None:
                raise ValueError("A page requires its number and original excerpt only")
            if not re.fullmatch(r"DOC-[0-9]{3}", self.source_id):
                raise ValueError("Expected DOC-nnn")
        else:
            if self.page_number is not None or self.excerpt is not None or self.origin != "source":
                raise ValueError("Only pages carry excerpts or model extractions")
            if (self.kind == "row") != (self.table is not None):
                raise ValueError("Only rows require a table")
            patterns = {
                "claims": r"CLM-[0-9]{3}", "encounters": r"ENC-[0-9]{4}",
                "patients": r"PAT-[0-9]{3}", "remittances": r"REM-[0-9]{3}",
                "authorizations": r"AR-[0-9]{3}", "document_index": r"DOC-[0-9]{3}",
                None: r"BR[0-9]{2}",
            }
            if not re.fullmatch(patterns[self.table], self.source_id):
                raise ValueError("Source ID does not match the V1.0 locator")
        return self


class Snapshot(Contract):
    investigation_id: UUID4
    investigation_version: Version
    evidence_version: Version
    recommendation_version: Version | None = None


class Invocation(Contract):
    investigation_id: UUID4
    invocation_id: UUID4
    parent_invocation_id: UUID4 | None = None
    agent_id: Agent

    @model_validator(mode="after")
    def check_parent(self) -> Self:
        if self.parent_invocation_id == self.invocation_id:
            raise ValueError("An invocation cannot parent itself")
        return self


class AgentTask(Invocation):
    invocation_id: UUID4 = Field(default_factory=uuid4)
    task_id: UUID4 = Field(default_factory=uuid4)
    claim_id: ClaimID
    investigation_version: Version
    objective: Text
    status: Literal["pending"] = "pending"


class Findings(Contract):
    evidence_status: EvidenceStatus
    evidence: tuple[EvidenceReference, ...] = ()
    gaps: tuple[Text, ...] = ()
    conflicts: tuple[Text, ...] = ()
    expected_payment_cents: Cents | None = None
    paid_amount_cents: Cents | None = None
    potential_exposure_cents: Cents | None = None

    @model_validator(mode="after")
    def check_facts(self) -> Self:
        if bool(self.conflicts) != (self.evidence_status == "conflicting"):
            raise ValueError("Keep unresolved conflicts explicit")
        if self.evidence_status == "complete" and (self.gaps or not self.evidence):
            raise ValueError("Complete evidence requires references and no gaps")
        if self.evidence_status == "complete" and any(e.origin != "source" for e in self.evidence):
            raise ValueError("Model extractions require independent source verification")
        return self


class AgentResult(Invocation, Findings):
    task_id: UUID4
    status: Literal["succeeded", "failed", "blocked", "cancelled"]
    summary: Text
    error_code: Key | None = None


class InvestigationState(Snapshot, Findings):
    investigation_id: UUID4 = Field(default_factory=uuid4)
    claim_id: ClaimID
    status: Status
    task_ids: tuple[UUID4, ...] = ()
    review_status: Literal["none", "clarification_pending", "approval_pending",
                           "approved", "rejected"] = "none"
    checkpoint_id: UUID4 | None = None
    decision_id: UUID4 | None = None

    @model_validator(mode="after")
    def check_review(self) -> Self:
        if self.review_status in ("approval_pending", "approved", "rejected"):
            if self.recommendation_version is None:
                raise ValueError("Action review requires a recommendation version")
        if self.review_status in ("approved", "rejected") and not self.decision_id:
            raise ValueError("A completed action review requires a decision reference")
        if self.review_status == "approved" and self.evidence_status != "complete":
            raise ValueError("Unresolved evidence cannot support approval")
        return self


class TraceEvent(Invocation):
    event_id: UUID4 = Field(default_factory=uuid4)
    task_id: UUID4
    attempt_id: UUID4
    kind: Literal["agent", "tool", "model", "human", "runtime"]
    timestamp: Timestamp
    status: Status
    input_ref: Key | None = None
    output_ref: Key | None = None
    error_code: Key | None = None
    duration_ms: Annotated[int, Field(ge=0)] | None = None
    evidence: tuple[EvidenceReference, ...] = ()
