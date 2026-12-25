"""One bounded V1.0 assessment. No runtime writes or routing."""
import re
from datetime import date

from pydantic import ValidationError

from backend.contracts.a02 import A02Result, A02Task
from backend.contracts.common import EvidenceReference
from backend.tools.claims import get_claim
from backend.tools.rules import calculate_exposure, get_payer_rules
from backend.tools.structured import get_encounter, get_patient, get_remittance
from backend.tools.validation import get_denial_definition


class _Unavailable(Exception):
    """Controlled tool or configuration failure."""


def investigate_claim(task: A02Task) -> A02Result:
    if not isinstance(task, A02Task):
        raise TypeError("Expected A02Task")
    context = task.model_dump(exclude={"objective", "status"})
    facts = {}
    refs = []
    gaps = []
    conflicts = []

    def finish(summary, outcome="undetermined", step="clarify_evidence",
               status="succeeded", error=None):
        quality = ("conflicting" if conflicts else "missing" if not refs else
                   "incomplete" if gaps or error else "complete")
        return A02Result(**context, **facts, evidence=tuple(refs), gaps=tuple(gaps),
                         conflicts=tuple(conflicts), evidence_status=quality,
                         status=status, summary=summary, error_code=error,
                         business_outcome=outcome, suggested_next_step=step)

    def cite(source, table, key):
        if (source.table, source.primary_key) != (table, key):
            raise _Unavailable
        refs.append(EvidenceReference(kind="row", table=table, source_id=key,
                                      source_version=source.version))

    def single(result, table, key):
        if result.status == "technical_failure":
            raise _Unavailable
        if result.status != "ok" or not result.matches:
            gaps.append(f"Missing {table} evidence or invalid identifier")
            return None
        for match in result.matches:
            cite(match.evidence, table, getattr(match.record, key))
        if len(result.matches) > 1:
            conflicts.append(f"Multiple {table} records without an approved selection rule")
            return None
        return result.matches[0].record

    def rule(identifier):
        result = get_payer_rules(identifier)
        if result.status != "ok" or len(result.rules) != 1:
            raise _Unavailable
        item = result.rules[0]
        if item.id != identifier:
            raise _Unavailable
        refs.append(EvidenceReference(kind="rule", source_id=item.id, source_version=item.version))
        return item.condition

    try:
        lookup = get_claim(task.claim_id)
        if lookup.status == "not_found":
            gaps.append("Claim not found")
            return finish("No matching claim", "claim_not_found", "stop")
        if lookup.status != "ok" or not lookup.claim or not lookup.evidence:
            raise _Unavailable
        claim = lookup.claim
        if claim.claim_id != task.claim_id:
            raise _Unavailable
        cite(lookup.evidence, "claims", claim.claim_id)
        for field in ("encounter_id", "member_id", "payer_id", "procedure_code",
                      "facility_id", "billed_amount_cents", "expected_payment_cents",
                      "authorization_reference"):
            facts[field] = getattr(claim, field)
        facts["submission_status"] = claim.claim_status
        facts["service_date"] = date.fromisoformat(claim.service_date) if claim.service_date else None
        for name, value in facts.items():
            if value is None and name != "authorization_reference":
                gaps.append(f"Missing claim {name}")

        patient = single(get_patient(claim.member_id), "patients", "patient_id")
        encounter = single(get_encounter(claim.encounter_id), "encounters", "encounter_id")
        remit = single(get_remittance(task.claim_id), "remittances", "remittance_id")
        if patient:
            if (patient.member_id, patient.payer_id) != (claim.member_id, claim.payer_id):
                conflicts.append("Patient member or payer differs from claim")
            else:
                facts.update(patient_id=patient.patient_id, plan_id=patient.plan_id)
                if not patient.plan_id:
                    gaps.append("Missing patient plan")
        if encounter:
            for field in ("encounter_id", "procedure_code", "facility_id", "service_date"):
                if getattr(encounter, field) != getattr(claim, field):
                    conflicts.append(f"Encounter {field} differs from claim")
            if patient and encounter.patient_id != patient.patient_id:
                conflicts.append("Encounter patient differs from member lookup")

        warranted = False
        if remit and (remit.claim_id, remit.payer_id) != (claim.claim_id, claim.payer_id):
            conflicts.append("Remittance claim or payer mismatch")
        elif remit:
            facts.update(adjudication_status=remit.adjudication_status,
                         denial_category=remit.denial_category,
                         paid_amount_cents=remit.paid_amount_cents)
            exposure = calculate_exposure(claim.expected_payment_cents, remit.paid_amount_cents)
            if exposure.status != "ok":
                gaps.append("Exposure inputs missing or invalid")
            else:
                facts["potential_exposure_cents"] = exposure.potential_exposure_cents
            if remit.adjudication_status == "PAID":
                rule("BR03")
                if remit.denial_category:
                    conflicts.append("Paid remittance also reports a denial")
            elif remit.adjudication_status == "DENIED":
                definition = get_denial_definition(remit.denial_category or "")
                if definition.status == "technical_failure":
                    raise _Unavailable
                if definition.status != "ok":
                    gaps.append("Missing or unsupported denial category")
                else:
                    item = definition.rule
                    refs.append(EvidenceReference(kind="rule", source_id=item.id,
                                                  source_version=item.version))
                    condition = rule("BR02")
                    threshold = re.fullmatch(
                        r"max\(0, expected_payment_cents - paid_amount_cents\) >= ([0-9]+)",
                        condition)
                    if not threshold:
                        raise _Unavailable
                    warranted = (exposure.status == "ok" and
                                 exposure.potential_exposure_cents >= int(threshold[1]))
            else:
                gaps.append("Missing or unsupported adjudication status")

        if conflicts or gaps:
            rule("BR06" if conflicts else "BR08")
            return finish("Clarify unresolved source evidence")
        if warranted:
            return finish("Configured denial meets exposure threshold. Active-case check pending.",
                          "authorization_investigation_warranted", "investigate_authorization")
        reason = ("Paid remittance" if remit.adjudication_status == "PAID"
                  else "Exposure below the configured threshold")
        return finish(reason,
                      "authorization_investigation_not_warranted", "stop")
    except (_Unavailable, OSError):
        gaps.append("Required tool or rule unavailable")
        try:
            return finish("Investigation interrupted", step="retry_lookup", status="failed",
                          error="tool_unavailable")
        except ValidationError:
            facts.clear()
            gaps.append("Invalid source format")
            return finish("Investigation interrupted", step="retry_lookup", status="failed",
                          error="tool_unavailable")
    except (ValueError, TypeError):
        facts.clear()
        gaps.append("Invalid source format")
        return finish("Source data requires clarification", status="blocked",
                      error="invalid_source")
