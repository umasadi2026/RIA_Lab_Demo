"""Answer-free case identifiers and outcome records. No scoring logic."""
from typing import Literal, Self

from pydantic import UUID4, model_validator

from .common import ClaimID, Contract, Key, Timestamp


class EvaluationCase(Contract):
    case_id: UUID4
    claim_id: ClaimID
    source_version: Key


class EvaluationResult(Contract):
    case_id: UUID4
    run_id: UUID4
    invocation_id: UUID4 | None = None
    rubric_version: Key
    timestamp: Timestamp
    mode: Literal["synthetic", "deterministic", "live"]
    outcome: Literal["PASS", "PARTIAL", "FAIL", "NOT_RUN"]
    critical_failures: tuple[Key, ...] = ()
    blocker: Key | None = None

    @model_validator(mode="after")
    def check_outcome(self) -> Self:
        if self.critical_failures and self.outcome != "FAIL":
            raise ValueError("Critical failures require FAIL")
        if self.outcome == "NOT_RUN":
            if not self.blocker or self.invocation_id is not None:
                raise ValueError("NOT_RUN requires a blocker and no invocation")
        elif self.blocker is not None or self.invocation_id is None:
            raise ValueError("An attempted evaluation requires an invocation and no blocker")
        return self
