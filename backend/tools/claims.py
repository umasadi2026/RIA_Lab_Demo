"""Deterministic lookup of a single source claim."""
import re
import sqlite3
from dataclasses import dataclass
from ._instrument import _observed
from typing import Literal

from .sources import _claim_row


@dataclass(frozen=True)
class Claim:
    claim_id: str
    encounter_id: str
    member_id: str
    payer_id: str
    procedure_code: str
    service_date: str
    facility_id: str
    billed_amount_cents: int
    expected_payment_cents: int
    authorization_reference: str | None
    submission_date: str
    claim_status: str


@dataclass(frozen=True)
class Provenance:
    primary_key: str
    table: str = "claims"
    key_column: str = "claim_id"
    database: str = "data/sources/healthcare_sources.db"
    version: str = "1.0"


@dataclass(frozen=True)
class ClaimResult:
    status: Literal["ok", "invalid_input", "not_found", "technical_failure"]
    claim: Claim | None = None
    evidence: Provenance | None = None
    error: str | None = None


@_observed
def get_claim(claim_id: str) -> ClaimResult:
    """Accept V1.0 identifiers (CLM- plus three ASCII digits)."""
    if type(claim_id) is not str or not re.fullmatch(r"CLM-[0-9]{3}", claim_id):
        return ClaimResult("invalid_input", error="expected_CLM_ddd")
    try:
        row = _claim_row(claim_id)
    except FileNotFoundError:
        return ClaimResult("technical_failure", error="source_missing")
    except PermissionError:
        return ClaimResult("technical_failure", error="source_denied")
    except (OSError, sqlite3.Error):
        return ClaimResult("technical_failure", error="database_read_failed")
    if row is None:
        return ClaimResult("not_found")
    claim = Claim(**dict(row))
    return ClaimResult("ok", claim, Provenance(claim.claim_id))
