"""D28-v1. Pure mapping of an already verified review and complete local preparation.

No store access, freshness assertion, authorization assessment or handoff.
"""
from collections import defaultdict, deque
import re

from backend import document_reviews as reviews
from backend.contracts.a03 import (PAYMENT, STATEMENT_EFFECTS, SUBMISSION, TRAINING, WARNING,
                                   ReviewBinding, ReviewedStatement)
from .a04_grounding import Preparation


def _statement_lines(document_id):
    submit = ("conditions", SUBMISSION)
    payment = ("limitations", PAYMENT)
    return {
        SUBMISSION: (submit,),
        PAYMENT: (payment,),
        SUBMISSION + " " + PAYMENT: (submit, payment),
        TRAINING: (("limitations", TRAINING),),
        document_id + " | " + WARNING: (("limitations", WARNING),),
    }


def _body(lines, decision):
    """Consume only the factual block. Never skip arbitrary text before a known statement."""
    d = decision
    ids = (d.member_id, d.plan_id, d.authorization_id, d.procedure_code, d.facility_id)
    if (d.intent != "approval" or d.uncertainties or not all(ids) or not d.payer_id
            or not d.effective_start_date or not d.effective_end_date
            or d.effective_start_date > d.effective_end_date):
        raise ValueError("Incomplete or ambiguous approval")
    dates = f"{d.effective_start_date} through {d.effective_end_date} (inclusive) APPROVED"
    payer = f"Fictional payer {d.payer_id} | Synthetic training document"
    issued = [f"Issued {d.issue_date}"] if d.issue_date else []
    row = " ".join(ids) + " " + dates
    compact = [payer, *issued, row]
    if lines[:len(compact)] == compact:
        return lines[len(compact):]

    # V1.0 letter layout. Names are metadata. No free-form qualifiers in the table.
    if (len(lines) < 7 or not d.issue_date
            or not re.fullmatch(r"[A-Z][a-z]+(?: [A-Z][a-z]+)* Health Plan", lines[0])
            or lines[1:4] != [payer, "Prior authorization approval", *issued]
            or not re.fullmatch(r"Dear Radiology Billing Team, The requested outpatient MRI for "
                                r"[A-Z][a-z]+ [A-Z][a-z]+ has been approved under the fictional plan below\.",
                                lines[4])
            or lines[5] != "Member identifier Plan Authorization reference Service Procedure identifier "
                           "Authorized facility Validity period Decision"
            or lines[6] != " ".join((*ids[:3], "MRI brain without contrast (synthetic procedure)",
                                     *ids[3:], dates))
            or lines[-1] != "1"):
        raise ValueError("Unrecognized approval context")
    return lines[7:-1]


def _map_document(doc, item):
    if len(doc.pages) != 1 or len(item.decisions) != 1 or item.document_id != doc.reference.source_id:
        raise ValueError("Expected one complete decision per single-page source")
    d, = item.decisions
    page, = doc.pages
    if (page.document_id != item.document_id or page.page_number != 1 or page.file_path != doc.path
            or doc.path != f"unstructured/{item.document_id}.pdf" or doc.error
            or not any("intent" in p.fields and "APPROVED" in p.page.excerpt.split() for p in d.passages)):
        raise ValueError("Missing original approval provenance")
    lines = [line for line in page.text.splitlines() if line.strip()]
    body = _body(lines, d)
    forms = _statement_lines(item.document_id)
    links = defaultdict(deque)
    for index, passage in enumerate(d.passages):
        excerpt = passage.page.excerpt
        if excerpt not in page.text:
            raise ValueError("Nonliteral passage")
        if not {"conditions", "limitations"}.intersection(passage.fields):
            continue
        terms = forms.get(excerpt)
        if not terms or tuple(field for field, _ in terms) != passage.fields:
            raise ValueError("Unknown or incorrectly attributed statement")
        links[excerpt].append(index)

    occurrences = {"conditions": [], "limitations": []}
    statements = []
    for line in body:
        if not links[line]:
            raise ValueError("Unaccounted source context")
        passage = links[line].popleft()
        for field, value in forms[line]:
            statements.append(ReviewedStatement(
                document_id=item.document_id, decision_id=d.decision_id, field=field,
                item_index=len(occurrences[field]), value=value, passage_indices=(passage,),
                effect=STATEMENT_EFFECTS[field, value]))
            occurrences[field].append(value)
    if any(links.values()):
        raise ValueError("Unmatched statement citation")
    for field, entries in occurrences.items():
        if tuple(entries) != getattr(d, field):
            raise ValueError("Restriction field differs from original occurrences")
    return statements


def bind_review(record: reviews.Record, prepared: Preparation, *, evidence_version: int) -> ReviewBinding:
    """Require a caller-supplied trusted review and its freshly prepared source context."""
    record = reviews.Record.model_validate(record.model_dump())
    review = record.decision
    result = review.request.candidate
    docs = prepared.context()
    if (type(evidence_version) is not int or review.evidence_version != evidence_version
            or review.decision != "confirm" or review.verification_status != "verified"
            or result.outcome != "candidate" or result.task != prepared.task
            or tuple(d.reference for d in docs) != result.task.documents
            or record.sources != reviews._bindings(prepared)
            or any(not re.fullmatch("[0-9A-F]{64}", s.pdf_sha256) for s in record.sources)
            or any(c.pages != (1,) for c in result.coverage)):
        raise ValueError("Incomplete or mismatched verified context")
    reviews._validate(prepared, review, record.attestation)
    statements = tuple(statement for doc, item in zip(docs, result.interpretations, strict=True)
                       for statement in _map_document(doc, item))
    return ReviewBinding(request_id=review.request_id, result_id=result.result_id,
                         invocation_id=result.invocation_id, evidence_version=evidence_version,
                         mapping_revision="D28-v1", statements=statements)
