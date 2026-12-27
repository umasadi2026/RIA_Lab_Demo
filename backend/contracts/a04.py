"""A04 transport boundaries. No source access, grounding or review execution."""
from datetime import date
from typing import Annotated, Literal, Self, get_args
from uuid import uuid4

from pydantic import Field, UUID4, model_validator

from .common import AgentResult, AgentTask, Contract, EvidenceReference, Key, Text, Timestamp, Version

DocumentID = Annotated[str, Field(pattern=r"^DOC-[0-9]{3}$")]
MemberID = Annotated[str, Field(pattern=r"^MEM-[0-9]{4}$")]
PayerID = Annotated[str, Field(pattern=r"^PAY-[0-9]{3}$")]
PlanID = Annotated[str, Field(pattern=r"^PLAN-[0-9]{3}$")]
FacilityID = Annotated[str, Field(pattern=r"^FAC-[0-9]{3}$")]


class A04Task(AgentTask):
    agent_id: Literal["A04"] = "A04"
    documents: tuple[EvidenceReference, ...]
    gaps: tuple[Text, ...] = ()
    member_id: MemberID | None = None
    payer_id: PayerID | None = None
    plan_id: PlanID | None = None
    facility_id: FacilityID | None = None
    procedure_code: Key | None = None
    service_date: date | None = None

    @model_validator(mode="after")
    def check_scope(self) -> Self:
        if not self.documents or len({d.source_id for d in self.documents}) != len(self.documents):
            raise ValueError("Require distinct authorized documents")
        if any(d.table != "document_index" or d.source_version != "1.0" for d in self.documents):
            raise ValueError("Expected V1.0 document index rows")
        if self.task_id == self.invocation_id:
            raise ValueError("Task and invocation identities must differ")
        return self


MaterialField = Literal["intent", "authorization_id", "member_id", "payer_id", "plan_id",
                        "procedure_code", "facility_id", "issue_date", "effective_start_date",
                        "effective_end_date", "conditions", "limitations"]


class Passage(Contract):
    fields: tuple[MaterialField, ...] = Field(min_length=1)
    page: EvidenceReference

    @model_validator(mode="after")
    def check_page(self) -> Self:
        if self.page.kind != "page":
            raise ValueError("Original page locator required")
        return self


class DocumentDecision(Contract):
    """One decision per record, even when the authorization ID repeats."""
    decision_id: Key
    intent: Literal["approval", "denial", "cancellation", "restriction", "ambiguous"]
    authorization_id: Key | None = None
    member_id: MemberID | None = None
    payer_id: PayerID | None = None
    plan_id: PlanID | None = None
    procedure_code: Key | None = None
    facility_id: FacilityID | None = None
    issue_date: date | None = None
    effective_start_date: date | None = None
    effective_end_date: date | None = None
    conditions: tuple[Text, ...] = ()
    limitations: tuple[Text, ...] = ()
    uncertainties: tuple[Text, ...] = ()
    passages: tuple[Passage, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def check_attribution(self) -> Self:
        cited = {field for p in self.passages for field in p.fields}
        material = {field for field in get_args(MaterialField) if getattr(self, field)}
        if cited != material:
            raise ValueError("Cite each stated field and only stated fields")
        return self


class DocumentInterpretation(Contract):
    """Untrusted model response for a single document. No authority fields."""
    document_id: DocumentID
    source_version: Literal["1.0"]
    outcome: Literal["findings", "no_findings", "uncertain", "unsupported"]
    decisions: tuple[DocumentDecision, ...] = ()
    gaps: tuple[Text, ...] = ()
    uncertainties: tuple[Text, ...] = ()
    conflicts: tuple[Text, ...] = ()

    @model_validator(mode="after")
    def check_decisions(self) -> Self:
        if self.outcome == "findings" and not self.decisions:
            raise ValueError("Missing candidate findings")
        if self.outcome == "no_findings" and self.decisions:
            raise ValueError("Unexpected candidate findings")
        if len({d.decision_id for d in self.decisions}) != len(self.decisions):
            raise ValueError("Duplicate decision identity")
        for decision in self.decisions:
            for passage in decision.passages:
                p = passage.page
                if (p.origin != "model_extracted" or p.source_id != self.document_id
                        or p.source_version != self.source_version):
                    raise ValueError("Candidate must cite its own unverified document")
        return self


class DocumentCoverage(Contract):
    document_id: DocumentID
    page_count: Version | None
    pages: tuple[Version, ...]

    @model_validator(mode="after")
    def check_pages(self) -> Self:
        if len(set(self.pages)) != len(self.pages) or any(
                self.page_count is None or p > self.page_count for p in self.pages):
            raise ValueError("Duplicate or out-of-range page")
        return self


class A04Result(AgentResult):
    agent_id: Literal["A04"] = "A04"
    result_id: UUID4 = Field(default_factory=uuid4)
    task: A04Task
    outcome: Literal["candidate", "no_findings", "incomplete_extraction",
                     "unsupported_interpretation", "unresolved", "technical_failure"]
    interpretations: tuple[DocumentInterpretation, ...] = ()
    coverage: tuple[DocumentCoverage, ...]
    grounding: Literal["not_checked", "supported", "partial", "unsupported"]
    grounding_findings: tuple[Text, ...] = ()
    verification_status: Literal["unverified"] = "unverified"
    suggested_next_step: Literal["human_verification", "clarification", "controlled_error"]

    @model_validator(mode="after")
    def check_result(self) -> Self:
        for key in ("investigation_id", "task_id", "invocation_id", "parent_invocation_id"):
            if getattr(self, key) != getattr(self.task, key):
                raise ValueError("Task correlation mismatch")
        if self.evidence_status == "complete" or any(x is not None for x in (
                self.expected_payment_cents, self.paid_amount_cents, self.potential_exposure_cents)):
            raise ValueError("A04 cannot establish clearance or financial findings")
        scope = {ref.source_id for ref in self.task.documents}
        pages = {c.document_id: c.pages for c in self.coverage}
        if set(pages) != scope or len(pages) != len(self.coverage):
            raise ValueError("Account for each authorized document exactly once")
        ids = [i.document_id for i in self.interpretations]
        if len(ids) != len(set(ids)) or not set(ids) <= scope:
            raise ValueError("Unauthorized or duplicate interpretation")
        if any(c.page_count != len(c.pages) for c in self.coverage) and self.outcome not in (
                "technical_failure", "incomplete_extraction"):
            raise ValueError("Unaccounted pages")
        citations = {p.page for i in self.interpretations for d in i.decisions for p in d.passages}
        if any(p.page_number not in pages[p.source_id] for p in citations):
            raise ValueError("Passage outside page coverage")
        if set(self.evidence) != set(self.task.documents) | citations:
            raise ValueError("Preserve index and candidate provenance")
        if any(c not in self.conflicts for i in self.interpretations for c in i.conflicts):
            raise ValueError("Preserve document conflicts")
        if self.grounding != "not_checked" and not self.grounding_findings:
            raise ValueError("Missing grounding findings")
        if self.outcome == "technical_failure":
            if self.status != "failed" or not self.error_code or self.suggested_next_step != "controlled_error":
                raise ValueError("Expected controlled failure")
        elif self.status != "succeeded" or self.error_code or self.suggested_next_step == "controlled_error":
            raise ValueError("Invalid business result")
        if self.outcome in ("candidate", "no_findings"):
            if (set(ids) != scope or self.suggested_next_step != "human_verification"
                    or self.evidence_status != "incomplete"
                    or self.conflicts or self.gaps or self.grounding in ("partial", "unsupported")
                    or any(i.outcome in ("uncertain", "unsupported") or i.gaps or i.uncertainties
                           for i in self.interpretations)
                    or any(d.intent == "ambiguous" or d.uncertainties
                           for i in self.interpretations for d in i.decisions)
                    or bool(citations) != (self.outcome == "candidate")):
                raise ValueError("Require consistent findings and mandatory human review")
        return self


class DocumentReviewRequest(Contract):
    request_id: UUID4 = Field(default_factory=uuid4)
    candidate: A04Result
    evidence_version: Version

    @model_validator(mode="after")
    def check_request(self) -> Self:
        if self.candidate.status != "succeeded":
            raise ValueError("Cannot review failed execution as a candidate")
        return self


class DocumentReviewDecision(Contract):
    """Human record only. Structural checks do not authenticate a reviewer."""
    request: DocumentReviewRequest
    request_id: UUID4
    result_id: UUID4
    investigation_id: UUID4
    investigation_version: Version
    evidence_version: Version
    reviewer_id: Key
    timestamp: Timestamp
    rationale: Text
    decision: Literal["confirm", "correct", "reject", "request_clarification"]
    verification_status: Literal["verified", "rejected", "clarification_required"]
    reviewed_pages: tuple[EvidenceReference, ...]
    corrections: tuple[DocumentDecision, ...] = ()

    @model_validator(mode="after")
    def check_binding(self) -> Self:
        request = self.request
        result = request.candidate
        if (self.request_id != request.request_id or self.result_id != result.result_id
                or self.investigation_id != result.investigation_id
                or self.investigation_version != result.task.investigation_version
                or self.evidence_version != request.evidence_version):
            raise ValueError("Stale or mismatched review")
        status = {"reject": "rejected", "request_clarification": "clarification_required"}
        if self.verification_status != status.get(self.decision, "verified"):
            raise ValueError("Inconsistent review disposition")
        expected = {(c.document_id, n) for c in result.coverage for n in c.pages}
        actual = {(p.source_id, p.page_number) for p in self.reviewed_pages}
        if not actual <= expected or any(p.kind != "page" or p.origin != "source"
                                        or p.source_version != "1.0" for p in self.reviewed_pages):
            raise ValueError("Review requires original in-scope pages")
        if bool(self.corrections) != (self.decision == "correct"):
            raise ValueError("Only correction records contain replacement findings")
        if self.verification_status != "verified":
            return self
        if (actual != expected or result.outcome not in ("candidate", "no_findings")
                or result.grounding != "supported"):
            raise ValueError("Complete reviewed coverage and supported grounding required")
        originals = {(p.source_id, p.page_number, p.excerpt) for p in self.reviewed_pages}
        if self.decision == "confirm" and any(
                (p.source_id, p.page_number, p.excerpt) not in originals
                for p in result.evidence if p.kind == "page"):
            raise ValueError("Original passages must support confirmation")
        replacements = set()
        for correction in self.corrections:
            identity = (correction.passages[0].page.source_id, correction.decision_id)
            if identity in replacements:
                raise ValueError("Duplicate correction for the same document decision")
            replacements.add(identity)
            if (correction.intent == "ambiguous" or correction.uncertainties or
                    len({p.page.source_id for p in correction.passages}) != 1
                    or any(p.page not in self.reviewed_pages for p in correction.passages)):
                raise ValueError("Corrections require reviewed source passages")
        return self
