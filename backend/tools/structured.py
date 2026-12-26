"""V1.0 source lookups. Candidate retrieval never decides applicability."""
import re
import sqlite3
from dataclasses import dataclass
from ._instrument import _observed
from typing import Literal

from .claims import Provenance
from .sources import _connection


@dataclass(frozen=True)
class Patient:
    patient_id: str
    first_name: str
    last_name: str
    date_of_birth: str
    member_id: str
    payer_id: str
    plan_id: str


@dataclass(frozen=True)
class Encounter:
    encounter_id: str
    patient_id: str
    encounter_type: str
    service_date: str
    procedure_code: str
    procedure_description: str
    provider_id: str
    facility_id: str
    department: str
    encounter_status: str


@dataclass(frozen=True)
class Remittance:
    remittance_id: str
    claim_id: str
    payer_id: str
    adjudication_date: str
    adjudication_status: str
    denial_category: str | None
    payer_message: str
    paid_amount_cents: int
    patient_responsibility_cents: int


@dataclass(frozen=True)
class Authorization:
    auth_record_id: str
    authorization_id: str
    member_id: str
    payer_id: str
    plan_id: str
    procedure_code: str
    facility_id: str
    effective_start_date: str
    effective_end_date: str
    authorization_status: str
    record_timestamp: str


@dataclass(frozen=True)
class DocumentReference:
    document_id: str
    document_type: str
    member_id: str | None
    payer_id: str
    document_title: str
    received_date: str
    file_path: str
    source_system: str


@dataclass(frozen=True)
class Match[T]:
    record: T
    evidence: Provenance


@dataclass(frozen=True)
class LookupResult[T]:
    status: Literal["ok", "invalid_input", "not_found", "technical_failure"]
    matches: tuple[Match[T], ...] = ()
    error: str | None = None


# Only these fixed operations can reach SQLite. All values are bound separately.
_OPERATIONS = {
    Patient: ("patients", "patient_id", "member_id = ?", ("MEM",)),
    Encounter: ("encounters", "encounter_id", "encounter_id = ?", ("ENC",)),
    Remittance: ("remittances", "remittance_id", "claim_id = ?", ("CLM",)),
    Authorization: ("authorizations", "auth_record_id",
                    "member_id = ? AND payer_id = ?", ("MEM", "PAY")),
    DocumentReference: ("document_index", "document_id",
                        "member_id = ? AND payer_id = ? AND document_type = 'PAYER_CORRESPONDENCE'",
                        ("MEM", "PAY")),
}

_WIDTH = {"MEM": 4, "ENC": 4, "CLM": 3, "PAY": 3}


def _lookup[T](model: type[T], *values: str) -> LookupResult[T]:
    table, key, predicate, prefixes = _OPERATIONS[model]
    for value, prefix in zip(values, prefixes, strict=True):
        pattern = prefix + "-[0-9]{" + str(_WIDTH[prefix]) + "}"
        if type(value) is not str or not re.fullmatch(pattern, value):
            return LookupResult("invalid_input", error=f"invalid_{prefix}_identifier")

    try:
        with _connection() as db:
            rows = db.execute(
                f"SELECT * FROM {table} WHERE {predicate} ORDER BY {key}", values
            )
            matches = tuple(
                Match(model(**dict(row)), Provenance(row[key], table, key))
                for row in rows
            )
    except FileNotFoundError:
        return LookupResult("technical_failure", error="source_missing")
    except PermissionError:
        return LookupResult("technical_failure", error="source_denied")
    except (OSError, sqlite3.Error):
        return LookupResult("technical_failure", error="database_read_failed")
    except (IndexError, TypeError):
        return LookupResult("technical_failure", error="source_schema_mismatch")
    return LookupResult("ok", matches) if matches else LookupResult("not_found")


@_observed
def get_patient(member_id: str) -> LookupResult[Patient]:
    """Keep all matching patients if a member ID occurs across payers."""
    return _lookup(Patient, member_id)


@_observed
def get_encounter(encounter_id: str) -> LookupResult[Encounter]:
    return _lookup(Encounter, encounter_id)


@_observed
def get_remittance(claim_id: str) -> LookupResult[Remittance]:
    return _lookup(Remittance, claim_id)


@_observed
def get_authorization(member_id: str, payer_id: str) -> LookupResult[Authorization]:
    """REL04 candidates, including cancellations and disputed records."""
    return _lookup(Authorization, member_id, payer_id)


@_observed
def find_documents(member_id: str, payer_id: str) -> LookupResult[DocumentReference]:
    """REL05 correspondence metadata, independent of structured approval status."""
    return _lookup(DocumentReference, member_id, payer_id)
