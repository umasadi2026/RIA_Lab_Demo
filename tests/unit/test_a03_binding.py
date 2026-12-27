"""D28 synthetic records only. No runtime, live evidence or provider access."""
from dataclasses import replace
from datetime import UTC, date, datetime
from unittest import TestCase
from uuid import uuid4

from backend import document_reviews as reviews
from backend.agents.a03_binding import bind_review
from backend.agents.a04_grounding import Preparation, PreparedDocument
from backend.contracts.a03 import A03Result, ReviewBinding
from backend.contracts.a04 import (A04Result, DocumentCoverage, DocumentDecision,
                                   DocumentReviewDecision, DocumentReviewRequest, Passage)
from backend.contracts.common import EvidenceReference
from tests.unit import test_a03, test_a04_grounding as fixtures

DOC = "DOC-851"
SUB = "Include the authorization reference when submitting the corresponding claim."
PAY = "Authorization alone does not guarantee payment."
TRAIN = "For simulation and training only. All identifiers and policy terms are fictional."
WARN = "SYNTHETIC - NOT FOR CARE OR BILLING"
FOOTER = DOC + " | " + WARN
PAIR = SUB + " " + PAY
LINES = (PAIR, TRAIN, FOOTER)
FIELDS = (("conditions", "limitations"), ("limitations",), ("limitations",))


def fixture(lines=LINES, fields=FIELDS, conditions=(SUB,), limitations=(PAY, TRAIN, WARN),
            source=None, letter=False):
    task = fixtures.task(DOC).model_copy(update={"claim_id": "CLM-851"})
    payer = "Fictional payer PAY-873 | Synthetic training document"
    issued = "Issued 2025-12-01"
    desc = "MRI brain without contrast (synthetic procedure) " if letter else ""
    row = ("MEM-0851 PLAN-892 AUTH-953 " + desc +
           "MRI-TEST FAC-854 2026-01-01 through 2026-12-31 (inclusive) APPROVED")
    header = (payer, issued, row)
    if letter:
        header = ("Example Health Plan", payer, "Prior authorization approval", issued,
                  "Dear Radiology Billing Team, The requested outpatient MRI for "
                  "Test Person has been approved under the fictional plan below.",
                  "Member identifier Plan Authorization reference Service Procedure identifier "
                  "Authorized facility Validity period Decision", row)
    text = "\n".join((*header, *(lines if source is None else source), "1" if letter else ""))
    page = fixtures.page(DOC, text=text)
    doc = PreparedDocument(task.documents[0], page.file_path, "A" * 64, "complete", (page,))
    prepared = Preparation(task, (doc,), 32000)

    def cite(excerpt, names):
        return Passage(fields=names, page=EvidenceReference(kind="page", source_version="1.0",
                       source_id=DOC, origin="model_extracted", page_number=1, excerpt=excerpt))

    passages = (cite(row, ("intent", "member_id", "plan_id", "authorization_id", "procedure_code",
                           "facility_id", "effective_start_date", "effective_end_date")),
                cite(payer, ("payer_id",)), cite(issued, ("issue_date",)),
                *(cite(line, names) for line, names in zip(lines, fields, strict=True)))
    decision = DocumentDecision(
        decision_id="example-7", intent="approval", authorization_id="AUTH-953", member_id="MEM-0851",
        plan_id="PLAN-892", payer_id="PAY-873", facility_id="FAC-854", procedure_code="MRI-TEST",
        issue_date=date(2025, 12, 1), effective_start_date=date(2026, 1, 1),
        effective_end_date=date(2026, 12, 31), conditions=conditions, limitations=limitations,
        passages=passages)
    result = A04Result(
        task=task, investigation_id=task.investigation_id, task_id=task.task_id,
        invocation_id=task.invocation_id, status="succeeded", summary="Synthetic",
        outcome="candidate", evidence_status="incomplete", grounding="supported",
        grounding_findings=("Synthetic",), suggested_next_step="human_verification",
        coverage=(DocumentCoverage(document_id=DOC, page_count=1, pages=(1,)),),
        interpretations=(fixtures.candidate(decision, key=DOC),),
        evidence=task.documents + tuple(p.page for p in passages))
    request = DocumentReviewRequest(candidate=result, evidence_version=2)
    review = DocumentReviewDecision(
        request=request, request_id=request.request_id, result_id=result.result_id,
        investigation_id=task.investigation_id, investigation_version=1, evidence_version=2,
        reviewer_id="synthetic", timestamp=datetime.now(UTC), rationale="Fixture only",
        decision="confirm", verification_status="verified",
        reviewed_pages=tuple(p.page.model_copy(update={"origin": "source"}) for p in passages))
    att = reviews.Attestation(originals_inspected=True, accuracy_checked=True, completeness_checked=True, gaps=())
    return reviews.Record(decision=review, attestation=att, sources=reviews._bindings(prepared)), prepared


class BindingTests(TestCase):
    def mapped(self, **kwargs):
        return bind_review(*fixture(**kwargs), evidence_version=2)

    def test_exact_letter(self):
        record, prepared = fixture(letter=True)
        before = record.model_dump_json()
        b = bind_review(record, prepared, evidence_version=2)
        self.assertEqual(before, record.model_dump_json())
        self.assertEqual((b.request_id, b.result_id, b.invocation_id, b.evidence_version, b.mapping_revision),
                         (record.decision.request_id, record.decision.result_id,
                          record.decision.request.candidate.invocation_id, 2, "D28-v1"))
        self.assertEqual([s.value for s in b.statements], [SUB, PAY, TRAIN, WARN])
        self.assertEqual([s.effect for s in b.statements], [
            "include_authorization_reference", "payment_not_guaranteed", "training_only", "no_care_or_billing"])
        self.assertEqual([s.passage_indices for s in b.statements], [(3,), (3,), (4,), (5,)])
        self.assertTrue(all(s.document_id == DOC and s.decision_id == "example-7" for s in b.statements))
        self.assertEqual(ReviewBinding.model_validate_json(b.model_dump_json()), b)

    def test_empty(self):
        b = self.mapped(lines=(), fields=(), conditions=(), limitations=())
        self.assertEqual(b.statements, ())

    def test_duplicate_order(self):
        b = self.mapped(lines=(TRAIN, PAIR, TRAIN, FOOTER),
                        fields=(("limitations",), *FIELDS), limitations=(TRAIN, PAY, TRAIN, WARN))
        self.assertEqual([(s.item_index, s.value, s.passage_indices) for s in b.statements],
                         [(0, TRAIN, (3,)), (0, SUB, (4,)), (1, PAY, (4,)), (2, TRAIN, (5,)), (3, WARN, (6,))])

    def test_invalid_serialized_reference(self):
        b = self.mapped()
        for change in (dict(effect="training_only"), dict(passage_indices=()),
                       dict(item_index=1), dict(field="limitations")):
            data = b.model_dump()
            data["statements"][0].update(change)
            with self.subTest(change=change), self.assertRaises(ValueError):
                ReviewBinding.model_validate(data)

    def test_unknown_and_mixed(self):
        for extra in ("Referral required.", "Not " + SUB, SUB + " Only if referred.", "CANCELLED"):
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                self.mapped(lines=(*LINES, extra), fields=(*FIELDS, ("conditions",)), conditions=(SUB, extra))

    def test_uncited_context(self):
        for source in (("Only if referred:", *LINES), (*LINES, "Approval withdrawn."),
                       ("Not " + PAIR, TRAIN, FOOTER), (PAIR + " Except MRI.", TRAIN, FOOTER),
                       (PAIR, TRAIN, TRAIN, FOOTER)):
            with self.subTest(source=source), self.assertRaises(ValueError):
                self.mapped(source=source)

    def test_wrong_field(self):
        with self.assertRaises(ValueError):
            self.mapped(lines=(SUB,), fields=(("limitations",),), conditions=(), limitations=(SUB,))

    def test_partial_and_misattributed(self):
        with self.assertRaises(ValueError):
            self.mapped(lines=(SUB,), fields=(("conditions",),), limitations=(), source=(PAIR,))
        with self.assertRaises(ValueError):
            self.mapped(lines=(PAIR,), fields=(("conditions",),), limitations=())

    def test_missing_or_reordered(self):
        for values in ((PAY, TRAIN), (TRAIN, PAY, WARN), (PAY, TRAIN, TRAIN, WARN)):
            with self.subTest(values=values), self.assertRaises(ValueError):
                self.mapped(limitations=values)
        with self.assertRaises(ValueError):
            self.mapped(lines=(), fields=(), conditions=(), limitations=(), source=LINES)

    def test_foreign_footer(self):
        with self.assertRaises(ValueError):
            self.mapped(lines=(PAIR, TRAIN, "DOC-888 | " + WARN))

    def test_review_and_source_integrity(self):
        r, p = fixture()
        doc, = p.documents
        for change in (dict(status="partial", error="gap"), dict(digest="B" * 64),
                       dict(pages=(replace(doc.pages[0], text="changed"),))):
            with self.subTest(change=change), self.assertRaises(ValueError):
                bind_review(r, replace(p, documents=(replace(doc, **change),)), evidence_version=2)
        with self.assertRaises(ValueError):
            bind_review(r, p, evidence_version=3)
        with self.assertRaises(ValueError):
            bind_review(r.model_copy(update={"attestation": r.attestation.model_copy(
                update={"accuracy_checked": False})}), p, evidence_version=2)
        with self.assertRaises(ValueError):
            bind_review(r.model_copy(update={"decision": r.decision.model_copy(
                update={"reviewed_pages": r.decision.reviewed_pages[:-1]})}), p, evidence_version=2)

    def test_legacy_and_bound_contract(self):
        f = test_a03.A03Contracts()
        f.setUp()
        legacy = f.result().model_dump_json()
        self.assertNotIn("review_binding", legacy)
        self.assertIsNone(A03Result.model_validate_json(legacy).review_binding)
        b = self.mapped()
        args = dict(parent_invocation_id=b.invocation_id, evidence=f.refs + (f.doc, f.page),
                    candidates=(test_a03.candidate(f.auth), test_a03.candidate(f.page)), review_binding=b)
        bound = f.result(**args)
        self.assertEqual(A03Result.model_validate_json(bound.model_dump_json()), bound)
        with self.assertRaises(ValueError):
            f.result(**(args | {"parent_invocation_id": uuid4()}))
        with self.assertRaises(ValueError):
            f.result(parent_invocation_id=b.invocation_id, review_binding=b)
