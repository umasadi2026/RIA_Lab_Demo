"""V1.0 evidence checks only. No workflow state, submission or approval."""
import json
import re
from dataclasses import dataclass
from ._instrument import _observed
from datetime import date

from .claims import get_claim
from .documents import extract_pdf_text
from .rules import Rule, calculate_exposure, get_payer_rules
from .sources import resolve_source
from .structured import (find_documents, get_authorization, get_encounter,
                         get_patient, get_remittance)


@dataclass(frozen=True)
class ReviewedEvidence:
    """Human-verified transcription. The tool checks page support, not meaning."""
    document_id: str
    page_number: int
    authorization_id: str
    member_id: str
    payer_id: str
    plan_id: str
    procedure_code: str
    facility_id: str
    effective_start_date: str
    effective_end_date: str
    authorization_status: str


@dataclass(frozen=True)
class Check:
    field: str
    status: str
    reason: str
    source: str


@dataclass(frozen=True)
class Validation:
    status: str
    checks: tuple[Check, ...]
    rules: tuple[str, ...]
    authorization_id: str | None = None


@dataclass(frozen=True)
class Definition:
    status: str
    rule: Rule | None = None
    error: str | None = None


@dataclass(frozen=True)
class Recovery:
    status: str
    reason: str
    sources: tuple[str, ...] = ()
    validation: Validation | None = None
    human_approval_required: bool = True


@_observed
def get_denial_definition(category: str) -> Definition:
    if type(category) is not str or not category.strip():
        return Definition("invalid_input")
    if category != "AUTHORIZATION":
        return Definition("unsupported")
    result = get_payer_rules("BR01")
    if result.status != "ok":
        return Definition(result.status if result.error else "unsupported", error=result.error)
    rule, = result.rules
    if "denial_category=AUTHORIZATION" not in rule.condition:
        return Definition("unsupported")
    return Definition("ok", rule)


_FIELDS = ("member_id", "payer_id", "plan_id", "procedure_code", "facility_id")
_DATES = ("effective_start_date", "effective_end_date")


def _day(value):
    try:
        parsed = date.fromisoformat(value)
        return parsed if parsed.isoformat() == value else None
    except (TypeError, ValueError):
        return None


def _compare(field, actual, expected, source, mismatch="invalid"):
    if any(not isinstance(x, str) or not x.strip() for x in (actual, expected)):
        return Check(field, "incomplete", "Missing comparison value", source)
    if actual != expected:
        return Check(field, mismatch, f"{actual} differs from {expected}", source)
    return Check(field, "valid", f"Matched {actual}", source)


def _candidate(row, expected, service, source):
    checks = [_compare(k, getattr(row, k), expected[k], source) for k in _FIELDS]
    ref = row.authorization_id
    checks.append(Check("authorization_id", "valid" if ref and ref.strip() else "incomplete",
                        ref or "Missing reference", source))
    start, end = (_day(getattr(row, field)) for field in _DATES)
    if not (start and end and service):
        checks.append(Check("validity", "incomplete", "Missing or malformed date", source))
    else:
        valid = start <= service <= end
        checks.append(Check("validity", "valid" if valid else "invalid",
                            f"Inclusive check {start} <= {service} <= {end}", source))
    status = row.authorization_status
    result = {"APPROVED": "valid", "CANCELLED": "invalid"}.get(status, "incomplete")
    checks.append(Check("approval", result, status or "Unknown status", source))
    return checks


def _supported(review):
    if type(review.page_number) is not int or review.page_number < 1:
        return False
    pages = extract_pdf_text(review.document_id)
    if pages.status != "ok" or review.page_number > len(pages.pages):
        return False
    text = pages.pages[review.page_number - 1].text
    for field in (*_FIELDS, *_DATES, "authorization_id", "authorization_status"):
        value = getattr(review, field)
        if not isinstance(value, str) or not value.strip():
            return False
        if not re.search(r"(?<![\w-])" + re.escape(value) + r"(?![\w-])", text):
            return False
    return True


@_observed
def validate_authorization(claim_id: str, reviewed: tuple[ReviewedEvidence, ...] = ()) -> Validation:
    """BR04–06/08. Missing page reviews cannot be waived by a caller flag."""
    checks = []
    rules = ("BR04", "BR05", "BR06", "BR08")

    def stop(status, reason, source):
        checks.append(Check("context", status, reason, source))
        return Validation(status, tuple(checks), rules)

    if not isinstance(reviewed, tuple) or not all(isinstance(r, ReviewedEvidence) for r in reviewed):
        return stop("invalid_input", "Expected a tuple of reviewed evidence", "BR05")
    lookup = get_claim(claim_id)
    if lookup.status != "ok":
        return stop(lookup.status, lookup.error or "Claim not found", "claims")
    c = lookup.claim
    context = f"claims/{c.claim_id}"
    encounter = get_encounter(c.encounter_id)
    patients = get_patient(c.member_id)
    for result, table in ((encounter, "encounters"), (patients, "patients")):
        if result.status != "ok":
            kind = "technical_failure" if result.status == "technical_failure" else "incomplete"
            return stop(kind, result.error or "Missing linked record", context + " " + table)
    e = encounter.matches[0].record
    context += f" encounters/{e.encounter_id}"
    linked = [m.record for m in patients.matches if m.record.patient_id == e.patient_id]
    if len(linked) != 1:
        return stop("conflicting", "Member and encounter patient disagree", context)
    p = linked[0]
    context += f" patients/{p.patient_id}"
    for field in ("procedure_code", "facility_id", "service_date"):
        checks.append(_compare(field, getattr(e, field), getattr(c, field), context, "conflicting"))
    for field in ("member_id", "payer_id"):
        checks.append(_compare(field, getattr(p, field), getattr(c, field), context, "conflicting"))
    expected = {k: getattr(c, k) for k in _FIELDS if k != "plan_id"}
    expected["plan_id"] = p.plan_id
    service = _day(c.service_date)
    if not service:
        checks.append(Check("service_date", "incomplete", "Invalid service date", context))

    auth = get_authorization(c.member_id, c.payer_id)
    docs = find_documents(c.member_id, c.payer_id)
    for result in (auth, docs):
        if result.status not in ("ok", "not_found"):
            return stop(result.status, result.error or "Source lookup failed", context)
    rows = [(m.record, "authorizations/" + m.evidence.primary_key) for m in auth.matches]
    indexed = {m.record.document_id for m in docs.matches}
    if any(type(r.document_id) is not str or r.document_id not in indexed for r in reviewed):
        return stop("invalid_input", "Review outside indexed correspondence", context)
    if not indexed:
        checks.append(Check("BR05", "valid", "No indexed correspondence for member and payer",
                            context + " document_index"))
    for doc in sorted(indexed):
        evidence = [r for r in reviewed if r.document_id == doc]
        if not evidence:
            checks.append(Check("BR05", "incomplete", "Review correspondence", "document_index/" + doc))
        for r in evidence:
            source = f"document_index/{doc} {doc}.pdf p.{r.page_number}"
            if _supported(r):
                rows.append((r, source))
                if r.authorization_status == "CANCELLED":
                    checks.append(Check("BR08", "incomplete",
                                        "Cancellation effect on service needs clarification", source))
            else:
                checks.append(Check("BR05", "incomplete", "Page support unverified", source))
    if not rows:
        checks.append(Check("BR05", "incomplete", "No verified candidates", context))
    seen = {}
    valid_ids = set()
    for row, source in rows:
        details = _candidate(row, expected, service, source)
        checks.extend(details)
        key = row.authorization_id
        if all(item.status == "valid" for item in details):
            valid_ids.add(key)
        if key:
            for other, origin in seen.setdefault(key, []):
                for field in (*_FIELDS, *_DATES, "authorization_status"):
                    a, b = getattr(row, field), getattr(other, field)
                    if a and b and a != b:
                        checks.append(Check(field, "conflicting", f"{a} versus {b}", origin + " " + source))
            seen[key].append((row, source))
    if len(valid_ids) > 1:
        checks.append(Check("authorization_id", "incomplete", "No reference selection rule", context))
    if valid_ids and any(item.status == "invalid" for item in checks):
        checks.append(Check("BR08", "incomplete", "Mixed candidates require clarification", context))
    statuses = {item.status for item in checks}
    status = next((s for s in ("conflicting", "incomplete", "invalid") if s in statuses), "valid")
    return Validation(status, tuple(checks), rules,
                      next(iter(valid_ids)) if status == "valid" else None)


def validate_recovery_option(claim_id: str, action: str,
                             reviewed: tuple[ReviewedEvidence, ...] = ()) -> Recovery:
    """Check recommendation support only. Never start a case or execute an action."""
    from .documents import Extraction, Page

    if action != "mock_corrected_claim":
        return Recovery("unsupported", "Only mock_corrected_claim is configured", ("BR07", "BR09"))
    result = get_claim(claim_id)
    refs = ["BR01", "BR02", "BR03", "BR07", "BR08", "BR09"]
    if result.status != "ok":
        return Recovery("clarification_required", result.error or result.status, tuple(refs))
    c = result.claim
    refs.append("claims/" + c.claim_id)
    payments = get_remittance(claim_id)
    if payments.status != "ok" or len(payments.matches) != 1:
        return Recovery("clarification_required", "Initial remittance unavailable or ambiguous", tuple(refs))
    rem = payments.matches[0].record
    refs.append("remittances/" + rem.remittance_id)
    if rem.payer_id != c.payer_id:
        return Recovery("clarification_required", "Payer mismatch", tuple(refs))
    if rem.adjudication_status == "PAID" or c.authorization_reference is not None:
        return Recovery("unsupported", "Paid or reference already supplied", tuple(refs))
    if rem.adjudication_status != "DENIED" or not rem.denial_category:
        return Recovery("clarification_required", "Denial evidence incomplete", tuple(refs))
    definition = get_denial_definition(rem.denial_category)
    if definition.status != "ok":
        return Recovery("unsupported" if definition.status == "unsupported" else "clarification_required",
                        "No verified BR01 definition", tuple(refs))
    amount = calculate_exposure(c.expected_payment_cents, rem.paid_amount_cents)
    if amount.status != "ok":
        return Recovery("clarification_required", "Financial inputs unavailable or invalid", tuple(refs))
    try:
        registry = json.loads(resolve_source("configuration/business_rules.json").read_text("utf-8"))
        threshold = registry["min_exposure_cents"]
        formula = registry["exposure_formula"]
        rules = registry["rules"]
        if (registry["version"] != "1.0" or type(threshold) is not int or threshold < 0
                or formula != "max(0, expected_payment_cents - paid_amount_cents)"
                or not isinstance(rules, list)):
            raise ValueError
        br02, = (Rule(**entry, version=registry["version"]) for entry in rules
                 if entry["id"] == "BR02")
        if (br02.condition != f"{formula} >= {threshold}"
                or not all(isinstance(s, str) and s.strip() for s in (br02.name, br02.action))):
            raise ValueError
    except (OSError, KeyError, TypeError, ValueError):
        return Recovery("clarification_required", "Registry or BR02 inconsistent or unavailable", tuple(refs))
    if (registry.get("policy_id") != "POL-001"
            or registry.get("human_approval_required_for_mock_correction") is not True):
        return Recovery("clarification_required", "Policy or approval configuration invalid", tuple(refs))
    doc = registry.get("policy_document_id")
    if type(doc) is not str or not re.fullmatch(r"DOC-[0-9]{3}", doc):
        return Recovery("clarification_required", "Invalid policy document ID", tuple(refs))
    if amount.potential_exposure_cents < threshold:
        return Recovery("unsupported", "Below BR02 threshold", tuple(refs))
    validation = validate_authorization(claim_id, reviewed)
    if validation.status != "valid":
        return Recovery("clarification_required", "Applicable approval unverified", tuple(refs), validation)
    policy = extract_pdf_text(doc)
    # POL-001 p.1 and minimal_business_context.md define the frozen scope.
    if (not isinstance(policy, Extraction) or policy.status != "ok"
            or not isinstance(policy.pages, tuple) or not policy.pages
            or not isinstance(policy.pages[0], Page)):
        return Recovery("clarification_required", "Policy page unavailable", tuple(refs), validation)
    page = policy.pages[0]
    if type(page.document_id) is not str or page.document_id != doc:
        return Recovery("clarification_required", "Policy document ID mismatch", tuple(refs), validation)
    if type(page.page_number) is not int or page.page_number != 1:
        return Recovery("clarification_required", "Invalid policy page number", tuple(refs), validation)
    encounter = get_encounter(c.encounter_id)
    patients = get_patient(c.member_id)
    if (not isinstance(page.text, str) or "POL-001" not in page.text
            or not encounter.matches or not patients.matches):
        return Recovery("clarification_required", "Policy or context unavailable", tuple(refs), validation)
    refs.append(f"{page.document_id}.pdf p.{page.page_number} POL-001")
    e = encounter.matches[0].record
    if (c.payer_id != "PAY-001" or c.procedure_code != "MRI-BRAIN-WO"
            or e.encounter_type != "OUTPATIENT" or c.facility_id != "FAC-001"
            or c.service_date < "2026-10-01" or not any(
                m.record.patient_id == e.patient_id and m.record.plan_id == "PLAN-001"
                for m in patients.matches)):
        return Recovery("unsupported", "Outside V1.0 policy scope", tuple(refs), validation)
    return Recovery("supported", "Recommendation only. Human approval required before mock preparation.",
                    tuple(refs), validation)
