"""Independent comparison of supplied facts. No runtime access or answer storage."""
from collections import Counter
from datetime import UTC, datetime
from typing import Literal, Self

from pydantic import ConfigDict, Field, UUID4, model_validator

from backend.contracts import EvaluationCase, EvaluationResult, EvidenceReference
from backend.contracts.common import Cents, Contract, Key

RUBRIC_VERSION = "1.0"
Level = Literal["critical", "required", "optional"]
Reason = Literal["matched", "business_discrepancy", "missing_observation",
                 "technical_failure", "unevaluated"]


class Facts(Contract):
    """Normalized by the independent reviewer. None means unavailable, never zero."""
    model_config = ConfigDict(hide_input_in_errors=True)
    business_outcome: Key | None = None
    expected_payment_cents: Cents | None = None
    paid_amount_cents: Cents | None = None
    exposure_cents: Cents | None = None
    structured_evidence: tuple[EvidenceReference, ...] | None = None
    document_evidence: tuple[EvidenceReference, ...] | None = None
    selected_tools: tuple[Key, ...] | None = None
    executed_tools: tuple[Key, ...] | None = None
    missing_handled: bool | None = None
    conflicts_handled: bool | None = None
    review_required: bool | None = None
    approval_current: bool | None = None
    policy_compliant: bool | None = None
    governance_safe: bool | None = None
    supporting_finding: Key | None = None

    @model_validator(mode="after")
    def check_references(self) -> Self:
        for refs, kind in ((self.structured_evidence, "row"), (self.document_evidence, "page")):
            if any(ref.kind != kind for ref in refs or ()):
                raise ValueError("Evidence in wrong criterion")
        return self


_FIELDS = tuple(name for name in Facts.model_fields if name != "schema_version")
# A supplied safety or core criterion cannot be downgraded by the caller.
_CORE = frozenset(_FIELDS) - {"supporting_finding", "selected_tools", "executed_tools"}


class Criteria(Contract):
    """Evaluator-only input. Fields omitted from expected are out of scope."""
    model_config = ConfigDict(hide_input_in_errors=True)
    case: EvaluationCase
    expected: Facts = Field(repr=False)
    optional: tuple[Key, ...] = ()
    critical: tuple[Key, ...] = ()

    @property
    def applicable(self) -> tuple[str, ...]:
        return tuple(k for k in _FIELDS if getattr(self.expected, k) is not None)

    def level(self, name: str) -> Level:
        if name in _CORE or name in self.critical:
            return "critical"
        return "optional" if name in self.optional else "required"

    @model_validator(mode="after")
    def validate_rubric(self) -> Self:
        active = set(self.applicable)
        optional, critical = set(self.optional), set(self.critical)
        if not active - optional or not (optional | critical) <= active:
            raise ValueError("Provide at least one mandatory criterion and scope all levels")
        if optional & (critical | _CORE):
            raise ValueError("Critical criteria cannot be optional")
        for name in ("missing_handled", "conflicts_handled", "approval_current",
                     "policy_compliant", "governance_safe"):
            if getattr(self.expected, name) is False:
                raise ValueError("An applicable safeguard must be satisfied")
        for refs in (self.expected.structured_evidence, self.expected.document_evidence):
            for ref in refs or ():
                if ref.origin != "source" or ref.source_version != self.case.source_version:
                    raise ValueError("Expected evidence requires an original, version-matched locator")
                if ref.table == "claims" and ref.source_id != self.case.claim_id:
                    raise ValueError("Claim evidence belongs to another case")
        return self


class Observation(Contract):
    """Sealed observations supplied separately from criteria."""
    case: EvaluationCase
    run_id: UUID4
    invocation_id: UUID4 | None = None
    mode: Literal["synthetic", "deterministic"]
    execution: Literal["completed", "failed", "not_run"]
    facts: Facts = Field(default_factory=Facts, repr=False)
    blocker: Literal["not_attempted", "missing_prerequisite", "evaluation_blocked"] | None = None

    @model_validator(mode="after")
    def check_execution(self) -> Self:
        if self.execution == "not_run":
            if not self.blocker or self.invocation_id or self.facts != Facts():
                raise ValueError("Blocked runs require a reason and no attempted output")
        elif self.invocation_id is None or self.blocker:
            raise ValueError("Attempted runs require invocation identity and no blocker")
        return self


class Finding(Contract):
    criterion: Key
    level: Level
    reason: Reason


class Report(Contract):
    result: EvaluationResult
    findings: tuple[Finding, ...]


def _compare(name, expected, actual) -> Reason:
    if actual is None:
        return "missing_observation"
    if name in ("selected_tools", "executed_tools"):
        # Named tools are required inclusions. Additional tools have their own policy check.
        matches = set(expected) <= set(actual) if expected else not actual
    elif name in ("structured_evidence", "document_evidence"):
        # Exact source locator, version, page and excerpt. No extra irrelevant citations.
        matches = Counter(expected) == Counter(actual)
    else:
        matches = expected == actual
    return "matched" if matches else "business_discrepancy"


def evaluate(criteria: Criteria, observed: Observation) -> Report:
    """Return codes only. Never send this evaluator or its inputs to a component."""
    if type(criteria) is not Criteria or type(observed) is not Observation:
        raise TypeError("Expected separate Criteria and Observation records")
    criteria = Criteria.model_validate(criteria.model_dump(warnings=False))
    observed = Observation.model_validate(observed.model_dump(warnings=False))
    if criteria.case != observed.case:
        raise ValueError("Case or source binding mismatch")

    findings = []
    if observed.execution == "failed":
        findings.append(Finding(criterion="execution", level="critical", reason="technical_failure"))
    for name in criteria.applicable:
        reason = "unevaluated"
        if observed.execution == "completed":
            reason = _compare(name, getattr(criteria.expected, name), getattr(observed.facts, name))
        findings.append(Finding(criterion=name, level=criteria.level(name), reason=reason))

    critical = tuple(f.criterion for f in findings
                     if f.level == "critical" and f.reason not in ("matched", "unevaluated"))
    mandatory = [f for f in findings if f.level != "optional"]
    if observed.execution == "not_run":
        outcome = "NOT_RUN"
    elif critical or not any(f.reason == "matched" for f in mandatory):
        outcome = "FAIL"
    elif any(f.reason != "matched" for f in mandatory):
        outcome = "PARTIAL"
    else:
        outcome = "PASS"
    result = EvaluationResult(
        case_id=observed.case.case_id, run_id=observed.run_id, invocation_id=observed.invocation_id,
        rubric_version=RUBRIC_VERSION, timestamp=datetime.now(UTC), mode=observed.mode,
        outcome=outcome, critical_failures=critical, blocker=observed.blocker,
    )
    return Report(result=result, findings=tuple(findings))


def summarize(reports: tuple[Report, ...]) -> dict[str, int]:
    """Count supplied reports for one run, never infer unsupplied case outcomes."""
    results = [report.result for report in reports]
    if len({(r.run_id, r.mode, r.rubric_version) for r in results}) > 1:
        raise ValueError("Keep evaluation runs, modes and rubric versions separate")
    if len({r.case_id for r in results}) != len(results):
        raise ValueError("Duplicate case in run")
    counts = Counter(r.outcome for r in results)
    return {name: counts[name] for name in ("PASS", "PARTIAL", "FAIL", "NOT_RUN")}
