"""A03 transport invariants only. WP03 owns applicability and page checks."""
from dataclasses import fields
import re
from typing import Annotated, Literal, Self

from pydantic import Field, UUID4, model_validator

from backend.tools.validation import ReviewedEvidence
from .a02 import A02Result
from .common import (AgentResult, AgentTask, ClaimID, Contract, EvidenceReference,
                     Key, Text, Version)


class A03Task(AgentTask):
    """Upstream context is advisory. Only trusted transcriptions enter reviewed."""
    agent_id: Literal["A03"] = "A03"
    upstream: A02Result | None = None
    reviewed: tuple[ReviewedEvidence, ...] = ()

    @model_validator(mode="after")
    def check_context(self) -> Self:
        prior = self.upstream
        if prior and (prior.claim_id != self.claim_id or
                      prior.investigation_id != self.investigation_id or
                      prior.investigation_version > self.investigation_version or
                      prior.invocation_id == self.invocation_id or prior.task_id == self.task_id):
            raise ValueError("Inconsistent upstream context")
        for item in self.reviewed:
            if (type(item.page_number) is not int or item.page_number < 1 or
                    not isinstance(item.document_id, str) or
                    not re.fullmatch(r"DOC-[0-9]{3}", item.document_id)):
                raise ValueError("Expected a reviewed document page")
            for field in fields(item):
                value = getattr(item, field.name)
                if field.name != "page_number" and (not isinstance(value, str) or not value.strip()):
                    raise ValueError("Incomplete transcription")
        return self


class AuthorizationCandidate(Contract):
    """Source row key or reviewed page identifies evidence independently of the reference."""
    source: EvidenceReference
    authorization_id: Key | None
    applicability: Literal["valid", "invalid", "incomplete", "conflicting"]
    findings: tuple[Text, ...]

    @model_validator(mode="after")
    def check_candidate(self) -> Self:
        if not self.findings or self.source.origin != "source":
            raise ValueError("Require source-grounded findings")
        if self.source.kind != "page" and self.source.table != "authorizations":
            raise ValueError("Expected an authorization row or reviewed page")
        if self.applicability == "valid" and not self.authorization_id:
            raise ValueError("Applicable approval requires an authorization identifier")
        return self


Index = Annotated[int, Field(ge=0)]

# Closed D28-v1 vocabulary. Only the source-context mapper can establish support.
SUBMISSION = "Include the authorization reference when submitting the corresponding claim."
PAYMENT = "Authorization alone does not guarantee payment."
TRAINING = "For simulation and training only. All identifiers and policy terms are fictional."
WARNING = "SYNTHETIC - NOT FOR CARE OR BILLING"
STATEMENT_EFFECTS = {
    ("conditions", SUBMISSION): "include_authorization_reference",
    ("limitations", PAYMENT): "payment_not_guaranteed",
    ("limitations", TRAINING): "training_only",
    ("limitations", WARNING): "no_care_or_billing",
}


class ReviewedStatement(Contract):
    """Zero-based occurrence and passage positions in one immutable document decision."""
    document_id: Annotated[str, Field(pattern=r"^DOC-[0-9]{3}$")]
    decision_id: Key
    field: Literal["conditions", "limitations"]
    item_index: Index
    value: Text
    passage_indices: tuple[Index, ...] = Field(min_length=1)
    effect: Literal["include_authorization_reference", "payment_not_guaranteed",
                    "training_only", "no_care_or_billing"]

    @model_validator(mode="after")
    def check_mapping(self) -> Self:
        if STATEMENT_EFFECTS.get((self.field, self.value)) != self.effect:
            raise ValueError("Unsupported statement or effect")
        return self


class ReviewBinding(Contract):
    """Transport reference only. Consumers must resolve and compare the verified record."""
    request_id: UUID4
    result_id: UUID4
    invocation_id: UUID4
    evidence_version: Version
    mapping_revision: Literal["D28-v1"]
    statements: tuple[ReviewedStatement, ...]

    @model_validator(mode="after")
    def check_positions(self) -> Self:
        counts = {}
        for item in self.statements:
            key = (item.document_id, item.decision_id, item.field)
            if (item.item_index != counts.get(key, 0)
                    or tuple(sorted(set(item.passage_indices))) != item.passage_indices):
                raise ValueError("Invalid statement occurrence or passage order")
            counts[key] = item.item_index + 1
        return self


class A03Result(AgentResult):
    agent_id: Literal["A03"] = "A03"
    claim_id: ClaimID
    investigation_version: Version
    authorization_outcome: Literal["valid", "invalid", "incomplete", "not_found",
                                   "conflicting", "technical_failure"]
    sufficiency: Literal["sufficient", "incomplete", "insufficient", "conflicting",
                         "technical_failure"]
    suggested_next_step: Literal["A04", "A05", "human_clarification", "controlled_error"]
    candidates: tuple[AuthorizationCandidate, ...] = ()
    correspondence_checked: bool
    pending_documents: tuple[Key, ...] = ()
    # None means unavailable, never an assertion of unrestricted evidence.
    review_binding: ReviewBinding | None = Field(default=None, exclude_if=lambda value: value is None)

    @model_validator(mode="after")
    def check_support(self) -> Self:
        rows = {e.source_id for e in self.evidence if e.table == "authorizations"}
        indexed = {e.source_id for e in self.evidence if e.table == "document_index"}
        binding = self.review_binding
        if binding is not None:
            pages = {e.source_id for e in self.evidence if e.kind == "page" and e.origin == "source"}
            if (self.parent_invocation_id != binding.invocation_id or not pages
                    or any(item.document_id not in pages for item in binding.statements)):
                raise ValueError("Unrelated reviewed document binding")
        pending = set(self.pending_documents)
        if not pending <= indexed or len(pending) != len(self.pending_documents):
            raise ValueError("Pending documents require distinct index references")
        for ref in self.evidence:
            if ref.table == "claims" and ref.source_id != self.claim_id:
                raise ValueError("Different claim")
            if ref.kind == "page" and ref.source_id not in indexed:
                raise ValueError("Unindexed page")
        structured = []
        for candidate in self.candidates:
            if candidate.source not in self.evidence:
                raise ValueError("Missing candidate provenance")
            if candidate.source.kind == "row":
                structured.append(candidate.source.source_id)
            if candidate.applicability == "conflicting" and not self.conflicts:
                raise ValueError("Preserve candidate conflicts")
        if set(structured) != rows or len(structured) != len(rows):
            raise ValueError("Preserve one candidate per authorization row")
        return self

    @model_validator(mode="after")
    def check_disposition(self) -> Self:
        outcome, step = self.authorization_outcome, self.suggested_next_step
        if self.sufficiency == "technical_failure":
            if (self.status != "failed" or not self.error_code or outcome != "technical_failure"
                    or step != "controlled_error" or self.evidence_status == "complete"):
                raise ValueError("Expected a controlled execution failure")
            return self
        if self.status != "succeeded" or self.error_code is not None:
            raise ValueError("Business assessment requires successful execution")
        if self.sufficiency == "sufficient":
            self._check_clearance()
        elif self.sufficiency == "conflicting":
            if (outcome != "conflicting" or not self.conflicts or
                    not (step == "human_clarification" or (step == "A04" and self.pending_documents))):
                raise ValueError("Preserve contradictions and identify any requested review")
        elif self.sufficiency == "incomplete":
            if (outcome != "incomplete" or self.evidence_status != "incomplete" or
                    step != "A04" or not self.pending_documents or not self.gaps):
                raise ValueError("Identify outstanding correspondence")
        elif (step != "human_clarification" or not self.gaps or self.pending_documents or
              not self.correspondence_checked or
              self.evidence_status not in ("missing", "incomplete") or
              outcome not in ("invalid", "incomplete", "not_found")):
            raise ValueError("Insufficiency requires an unresolved gap without pending review")
        return self

    def _check_clearance(self) -> None:
        rules = {e.source_id for e in self.evidence if e.kind == "rule"}
        tables = {e.table for e in self.evidence}
        reviewed = {c.source.source_id for c in self.candidates if c.source.kind == "page"}
        if (self.authorization_outcome != "valid" or self.suggested_next_step != "A05"
                or self.evidence_status != "complete" or not self.correspondence_checked
                or self.pending_documents or not {"BR04", "BR05"} <= rules
                or not {"claims", "encounters", "patients"} <= tables):
            raise ValueError("Missing applicability or BR05 support")
        if any(e.table == "document_index" and e.source_id not in reviewed for e in self.evidence):
            raise ValueError("Indexed correspondence lacks reviewed page support")
        if (len({c.authorization_id for c in self.candidates}) != 1 or
                any(c.applicability != "valid" for c in self.candidates)):
            raise ValueError("Expected one unambiguous applicable approval")
