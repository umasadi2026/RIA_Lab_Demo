"""Human governance records. Valid structure does not confer authority."""
from typing import Literal, Self
from uuid import uuid4

from pydantic import Field, UUID4, model_validator

from .common import EvidenceReference, Key, Snapshot, Text, Timestamp


class HumanReviewDecision(Snapshot):
    decision_id: UUID4 = Field(default_factory=uuid4)
    request_id: UUID4
    supersedes_id: UUID4 | None = None
    reviewer_id: Key
    timestamp: Timestamp
    review_type: Literal["evidence_clarification", "recovery_approval"]
    decision: Literal["clarify", "request_evidence", "escalate", "approve", "reject"]
    reason: Text
    evidence: tuple[EvidenceReference, ...]

    @model_validator(mode="after")
    def check_decision(self) -> Self:
        if self.supersedes_id == self.decision_id:
            raise ValueError("Cannot supersede the same decision")
        if self.review_type == "evidence_clarification":
            if self.decision not in ("clarify", "request_evidence", "escalate"):
                raise ValueError("Clarification cannot approve or reject a recovery action")
        elif self.decision == "clarify" or self.recommendation_version is None:
            raise ValueError("Recovery review requires an action decision and version")
        if self.decision in ("approve", "clarify") and (
            not self.evidence or any(ref.origin != "source" for ref in self.evidence)
        ):
            raise ValueError("Require original evidence for clarification or approval")
        return self


class HumanFeedback(Snapshot):
    feedback_id: UUID4 = Field(default_factory=uuid4)
    decision_id: UUID4
    reviewer_id: Key
    timestamp: Timestamp
    evidence: tuple[EvidenceReference, ...]
    comment: Text
    status: Literal["candidate"] = "candidate"
