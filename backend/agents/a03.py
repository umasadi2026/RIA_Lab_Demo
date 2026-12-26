"""Standalone V1.0 authorization assessment. WP03 owns all applicability checks."""
import re
from collections import Counter
from datetime import date
from typing import Iterable

from backend.contracts.a03 import A03Result, A03Task, AuthorizationCandidate
from backend.contracts.common import EvidenceReference
from backend.tools.rules import get_payer_rules
from backend.tools.validation import Check, Validation, validate_authorization


_ROW = re.compile(r"(claims|patients|encounters|authorizations|document_index)/([\w-]+)")
_PAGE = re.compile(r"document_index/(DOC-[0-9]{3}) \1\.pdf p\.([0-9]+)")
_CONTEXT = ("procedure_code", "facility_id", "service_date", "member_id", "payer_id")
_FIELDS = ("member_id", "payer_id", "plan_id", "procedure_code", "facility_id",
           "authorization_id", "validity", "approval")


def _row(table, key):
    return EvidenceReference(kind="row", table=table, source_id=key, source_version="1.0")


def _check_clearance(task, validation, groups):
    """Accept only the complete WP03 V1.0 positive response shape."""
    checks = validation.checks
    context = checks[0].source
    if (not re.fullmatch(f"claims/{task.claim_id}" + r" encounters/ENC-[0-9]{4} patients/PAT-[0-9]{3}", context)
            or tuple(c.field for c in checks[:5]) != _CONTEXT
            or any(c.source != context for c in checks[:5])):
        raise ValueError("Incomplete claim context")
    expected = {}
    for check in checks[:5]:
        match = re.fullmatch(r"Matched (\S+)", check.reason)
        if not match:
            raise ValueError("Unknown match description")
        expected[check.field] = match[1]
    service = date.fromisoformat(expected["service_date"])
    remaining = checks[5:]
    if not task.reviewed:
        empty_index = Check("BR05", "valid", "No indexed correspondence for member and payer",
                            context + " document_index")
        if remaining[:1] != (empty_index,):
            raise ValueError("Missing explicit index result")
        remaining = remaining[1:]
    if not groups or remaining != tuple(c for group in groups for c in group):
        raise ValueError("Unexpected or unconsumed checks")

    pages = Counter()
    periods = set()
    for group in groups:
        values = {c.field: c.reason for c in group}
        plan = values["plan_id"].removeprefix("Matched ")
        if not re.fullmatch(r"PLAN-[0-9]{3}", plan):
            raise ValueError("Invalid plan description")
        expected.setdefault("plan_id", plan)
        if (any(values[k] != f"Matched {expected[k]}" for k in _FIELDS[:5])
                or values["approval"] != "APPROVED"):
            raise ValueError("Contradictory candidate description")
        parts = values["validity"].split(" <= ")
        if len(parts) != 3 or not parts[0].startswith("Inclusive check "):
            raise ValueError("Unknown validity description")
        start = date.fromisoformat(parts[0].removeprefix("Inclusive check "))
        end = date.fromisoformat(parts[2])
        periods.add((start, end))
        if not start <= service <= end or values["validity"] != f"Inclusive check {start} <= {service} <= {end}":
            raise ValueError("Contradictory validity description")
        page = _PAGE.fullmatch(group[0].source)
        if page:
            pages[(page[1], int(page[2]), values["authorization_id"], *[expected[k] for k in _FIELDS[:5]],
                   str(start), str(end), values["approval"])] += 1
    if len(periods) > 1:
        raise ValueError("Contradictory periods for the same approval")
    if pages != Counter((r.document_id, r.page_number, r.authorization_id, r.member_id, r.payer_id,
                         r.plan_id, r.procedure_code, r.facility_id, r.effective_start_date,
                         r.effective_end_date, r.authorization_status) for r in task.reviewed):
        raise ValueError("Reviewed evidence coverage mismatch")


def _candidate_checks(checks: tuple[Check, ...]) -> Iterable[list[Check]]:
    """WP03 emits contiguous per-candidate checks, including repeated same-page reviews."""
    group = []
    for check in checks:
        if check.status == "conflicting":
            continue  # Joint comparisons belong to the assessment, not one record.
        if not (check.source.startswith("authorizations/") or _PAGE.fullmatch(check.source)):
            continue
        if check.field in ("BR05", "BR08"):
            continue
        if group and group[0].source != check.source:
            raise ValueError("Interrupted candidate checks")
        group.append(check)
        if check.field == "approval":
            if tuple(c.field for c in group) != _FIELDS:
                raise ValueError("Unexpected candidate check sequence")
            yield group
            group = []
    if group:
        raise ValueError("Truncated candidate checks")


def _candidate(group, reviewed):
    source = group[0].source
    identifier, = [c for c in group if c.field == "authorization_id"]
    key = identifier.reason if identifier.status == "valid" else None
    page = _PAGE.fullmatch(source)
    if page:
        doc, number = page[1], int(page[2])
        # The validator requires this exact token on the reviewed page.
        if not any((r.document_id, r.page_number, r.authorization_id) == (doc, number, key)
                   for r in reviewed):
            raise ValueError("Unbound review")
        ref = EvidenceReference(kind="page", source_version="1.0", source_id=doc,
                                page_number=number, excerpt=key)
    else:
        ref = _row("authorizations", source.removeprefix("authorizations/"))
    statuses = {c.status for c in group}
    applicability = next((s for s in ("incomplete", "invalid") if s in statuses), "valid")
    return AuthorizationCandidate(source=ref, authorization_id=key, applicability=applicability,
                                  findings=tuple(f"{c.field} {c.status}: {c.reason}" for c in group))


def _assessment(task: A03Task, validation: Validation) -> dict:
    checks = validation.checks
    refs = dict.fromkeys(_row(table, key) for c in checks for table, key in _ROW.findall(c.source))
    prior = task.upstream
    if prior:
        for table, value in (("patients", prior.patient_id), ("encounters", prior.encounter_id)):
            if value and any(r.table == table and r.source_id != value for r in refs):
                raise ValueError("Upstream source mismatch")
        for check in checks:
            if check.status != "valid" or not check.source.startswith("claims/"):
                continue
            if check.field in ("member_id", "payer_id", "procedure_code", "facility_id", "service_date"):
                value = getattr(prior, check.field)
                if value is not None and check.reason != f"Matched {value}":
                    raise ValueError("Upstream context differs from verified source")

    registry = get_payer_rules()
    rules = {r.id: r.version for r in registry.rules}
    if registry.status != "ok" or not set(validation.rules) <= rules.keys():
        raise ValueError("Missing rule provenance")
    for key in validation.rules:
        refs[EvidenceReference(kind="rule", source_id=key, source_version=rules[key])] = None

    groups = tuple(_candidate_checks(checks))
    if validation.status == "valid":
        _check_clearance(task, validation, groups)
    candidates = tuple(_candidate(group, task.reviewed) for group in groups)
    if prior and prior.plan_id and any(
            c.field == "plan_id" and c.status == "valid" and c.reason != f"Matched {prior.plan_id}"
            for c in checks):
        raise ValueError("Upstream plan differs from verified source")
    for candidate in candidates:
        refs[candidate.source] = None
    pending = tuple(dict.fromkeys(key for c in checks
                                  if c.field == "BR05" and c.status == "incomplete"
                                  for table, key in _ROW.findall(c.source)
                                  if table == "document_index"))
    checked = any(c.field == "BR05" or "document_index/" in c.source for c in checks)
    conflicts = tuple(f"{c.source} {c.field}: {c.reason}" for c in checks if c.status == "conflicting")
    gaps = tuple(f"{c.source} {c.field}: {c.reason}" for c in checks
                 if c.status in ("invalid", "incomplete"))

    outcome = validation.status
    step = "human_clarification"
    if conflicts:
        sufficiency = quality = "conflicting"
        if pending:
            step = "A04"
        summary = "Preserve contradictory evidence pending review."
    elif pending:
        sufficiency = quality = "incomplete"
        step = "A04"
        summary = "Review indexed correspondence before deciding applicability."
    elif outcome == "valid":
        if not validation.authorization_id or any(
                c.authorization_id != validation.authorization_id for c in candidates):
            raise ValueError("Inconsistent approval")
        sufficiency, quality, step = "sufficient", "complete", "A05"
        summary = "Applicable approval supported. Recovery assessment may follow."
    else:
        sufficiency = "insufficient"
        quality = "incomplete" if candidates else "missing"
        summary = "Applicable approval not established. Clarification required."
    return dict(status="succeeded", summary=summary, authorization_outcome=outcome,
                evidence_status=quality, sufficiency=sufficiency, suggested_next_step=step,
                correspondence_checked=checked, pending_documents=pending, candidates=candidates,
                evidence=tuple(refs), conflicts=conflicts, gaps=gaps)


def investigate_authorization(task: A03Task) -> A03Result:
    """Evaluate one typed request. No state changes, routing or recovery actions."""
    if type(task) is not A03Task:
        raise TypeError("Expected A03Task")
    task = A03Task.model_validate_json(task.model_dump_json(warnings=False))
    context = task.model_dump(exclude={"objective", "status", "reviewed", "upstream"})
    prior = task.upstream
    if prior and (prior.status != "succeeded" or prior.evidence_status != "complete"
                  or prior.business_outcome != "authorization_investigation_warranted"
                  or prior.suggested_next_step != "investigate_authorization"
                  or prior.adjudication_status != "DENIED" or prior.denial_category != "AUTHORIZATION"):
        raise ValueError("Ineligible upstream assessment")

    def failure(code):
        return A03Result(**context, status="failed", error_code=code, evidence_status="incomplete",
                         authorization_outcome="technical_failure", sufficiency="technical_failure",
                         suggested_next_step="controlled_error", correspondence_checked=False,
                         summary="Authorization assessment could not be completed.")

    try:
        validation = validate_authorization(task.claim_id, task.reviewed)
        if type(validation) is not Validation:
            return failure("invalid_validation_context")
        if validation.status in ("technical_failure", "invalid_input", "not_found"):
            return failure("validation_" + validation.status)
        checks = validation.checks
        if (validation.rules != ("BR04", "BR05", "BR06", "BR08")
                or not isinstance(checks, tuple) or not checks
                or any(type(c) is not Check or not all(isinstance(x, str) and x.strip()
                       for x in (c.field, c.status, c.reason, c.source))
                       or c.status not in ("valid", "invalid", "incomplete", "conflicting")
                       for c in checks)):
            return failure("invalid_validation_context")
        statuses = {c.status for c in checks}
        if (validation.status != next(s for s in ("conflicting", "incomplete", "invalid", "valid")
                                      if s in statuses) or
                (validation.status != "valid" and validation.authorization_id is not None)):
            return failure("invalid_validation_context")
        if any(c.field == "context" and c.status == "incomplete" for c in validation.checks):
            return failure("linked_context_unavailable")
        return A03Result(**context, **_assessment(task, validation))
    except OSError:
        return failure("source_unavailable")
    except (ValueError, TypeError):
        return failure("invalid_validation_context")
