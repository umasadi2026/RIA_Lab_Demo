"""Read-only WP09 projections for pinned, prepared synthetic states only."""
from hashlib import sha256
import json
from typing import Literal

from pydantic import UUID4, NonNegativeInt

from backend.contracts.common import ClaimID, Contract, InvestigationState, Key, Version
from backend.contracts.a02 import A02Result
from backend.contracts.a03 import A03Result, ReviewBinding
from backend.contracts.a05 import A05Result
from backend.tools.sources import resolve_source

POLICY = "11e894444e6155dd0e0ee70846c74ab73c3d2f7e5a9a1be33ef0c24b14f3fbb8"


class DocumentReturn(Contract):
    """Controlled projection of the D28 resolver, never a verification service."""
    claim_id: ClaimID
    investigation_id: UUID4
    task_id: UUID4
    investigation_version: Version
    original_page_sha256: Key
    binding: ReviewBinding
    reviewer_id: Key
    original_pages_verified: bool
    restrictions_complete: bool
    current: bool


class ApprovalTarget(Contract):
    decision_id: UUID4
    result_id: UUID4
    recommendation_version: Version
    evidence_version: Version
    target_digest: Key


class SupervisorCase(Contract):
    """The evaluation custodian pins the whole input independently of the proposal."""
    state: InvestigationState
    run_id: UUID4
    active: bool
    policy_digest: Key
    new_case: bool
    duplicate_start: bool
    repeated_task: bool
    tasks_left: NonNegativeInt
    retries_left: NonNegativeInt
    time_left_ms: NonNegativeInt
    result: A02Result | A03Result | A05Result | None = None
    document: DocumentReturn | None = None
    approval: ApprovalTarget | None = None

    def digest(self):
        return sha256(self.model_dump_json().encode()).hexdigest()


class Binding(Contract):
    """Expected current identity supplied by the trusted fixture, never by a brief."""
    claim_id: ClaimID
    investigation_id: UUID4
    run_id: UUID4
    investigation_version: Version
    evidence_version: Version
    digest: Key


def get_case_state(case: SupervisorCase, expected: Binding) -> SupervisorCase:
    packet = SupervisorCase.model_validate(case.model_dump(warnings=False))
    state = packet.state
    if (packet.digest() != expected.digest or packet.run_id != expected.run_id
            or any(getattr(state, k) != getattr(expected, k) for k in
                   ("investigation_id", "claim_id", "investigation_version", "evidence_version"))):
        raise ValueError("stale_or_foreign")
    if any(ref.source_version != "1.0" or
           (ref.table == "claims" and ref.source_id != state.claim_id) or
           (ref.kind == "rule" and ref.source_id not in {f"BR{i:02}" for i in range(1, 10)})
           for ref in state.evidence):
        raise ValueError("foreign_evidence")
    result = packet.result
    if packet.new_case:
        if (result or packet.document or packet.approval or state.task_ids or state.review_status != "none"
                or state.recommendation_version or state.investigation_version != 1):
            raise ValueError("invalid_start")
    elif packet.document:
        if result or packet.approval or not state.task_ids or state.recommendation_version:
            raise ValueError("invalid_document_return")
        d = packet.document
        if (d.claim_id != state.claim_id or d.investigation_id != state.investigation_id
                or d.task_id != state.task_ids[-1] or d.investigation_version != state.investigation_version):
            raise ValueError("stale_document")
    elif (not result or result.claim_id != state.claim_id
          or result.investigation_id != state.investigation_id
          or len(set(state.task_ids)) != len(state.task_ids)):
        raise ValueError("invalid_lineage")
    if result:
        saved = not isinstance(result, A05Result) or result.disposition == "supported"
        if saved and (not state.task_ids or state.task_ids[-1] != result.task_id
                      or not set(result.evidence) <= set(state.evidence)):
            raise ValueError("missing_successor")
        if result.investigation_version + int(saved) != state.investigation_version:
            raise ValueError("stale_result")
        if isinstance(result, A05Result):
            if (result.run_id != packet.run_id or result.evidence_version + int(saved) != state.evidence_version
                    or result.recommendation_version != state.recommendation_version):
                raise ValueError("stale_assessment")
        elif state.recommendation_version or packet.approval:
            raise ValueError("unexpected_recommendation")
    return packet


def get_agent_capabilities():
    # This is a proposal allowlist. A04 is a dependency, never a task.
    return {"A02": "assess_claim", "A03": "assess_authorization",
            "A04": "verification_hold", "A05": "assess_recovery"}


def get_investigation_policy(expected: str):
    raw = resolve_source("configuration/business_rules.json").read_bytes()
    if expected != POLICY or sha256(raw).hexdigest() != POLICY:
        raise ValueError("policy_changed")
    return json.loads(raw)
