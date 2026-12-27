"""Synthetic A04 message checks only. No document, model or review execution."""
import unittest
from datetime import UTC, date, datetime
from uuid import uuid4

from pydantic import ValidationError

from backend.contracts.a04 import (
    A04Result, A04Task, DocumentCoverage, DocumentDecision, DocumentInterpretation,
    DocumentReviewDecision, DocumentReviewRequest, Passage,
)
from backend.contracts.common import EvidenceReference
from backend.contracts.a03 import A03Task


class DocumentContracts(unittest.TestCase):
    def setUp(self):
        self.doc = EvidenceReference(kind="row", table="document_index", source_id="DOC-811",
                                     source_version="1.0")
        self.page = EvidenceReference(kind="page", source_id="DOC-811", source_version="1.0",
                                      origin="model_extracted", page_number=1, excerpt="Synthetic approval")
        self.original = self.page.model_copy(update={"origin": "source"})
        self.task = A04Task(investigation_id=uuid4(), investigation_version=3, claim_id="CLM-811",
                            objective="Review correspondence", parent_invocation_id=uuid4(),
                            documents=(self.doc,), member_id="MEM-0811", service_date=date(2026, 1, 1))
        self.decision = DocumentDecision(decision_id="one", intent="approval", authorization_id="AUTH-811",
                                         passages=(Passage(fields=("intent", "authorization_id"),
                                                           page=self.page),))
        self.interpretation = DocumentInterpretation(document_id="DOC-811", source_version="1.0",
                                                      outcome="findings", decisions=(self.decision,))
        self.coverage = DocumentCoverage(document_id="DOC-811", page_count=1, pages=(1,))
        self.result = A04Result(task=self.task, task_id=self.task.task_id,
                                investigation_id=self.task.investigation_id,
                                invocation_id=self.task.invocation_id,
                                parent_invocation_id=self.task.parent_invocation_id,
                                status="succeeded", summary="Synthetic candidate", outcome="candidate",
                                evidence_status="incomplete", evidence=(self.doc, self.page),
                                interpretations=(self.interpretation,), coverage=(self.coverage,),
                                grounding="supported", grounding_findings=("Fixture only",),
                                suggested_next_step="human_verification")

    def change(self, item, **updates):
        return type(item).model_validate(item.model_dump() | updates)

    def review(self, result=None, **updates):
        req = DocumentReviewRequest(candidate=result or self.result, evidence_version=2)
        data = dict(request=req, request_id=req.request_id, result_id=req.candidate.result_id,
                    investigation_id=self.task.investigation_id, investigation_version=3,
                    evidence_version=2, reviewer_id="reviewer", timestamp=datetime.now(UTC),
                    rationale="Synthetic review", decision="confirm", verification_status="verified",
                    reviewed_pages=(self.original,))
        return DocumentReviewDecision(**(data | updates))

    def test_round_trips(self):
        for item in (self.task, self.interpretation, self.result, self.review()):
            self.assertEqual(type(item).model_validate_json(item.model_dump_json()), item)

    def test_invalid_task(self):
        with self.assertRaises(ValidationError):
            A04Task()
        for change in (dict(investigation_version=0), dict(claim_id="../"), dict(documents=()),
                       dict(documents=(self.doc, self.doc)), dict(documents=(self.page,)),
                       dict(parent_invocation_id=self.task.invocation_id), dict(member_id="x"),
                       dict(file_path="outside.pdf"), dict(documents=("C:/other.pdf",))):
            with self.subTest(change=change), self.assertRaises(ValidationError):
                self.change(self.task, **change)

    def test_correlation(self):
        for key in ("investigation_id", "invocation_id", "parent_invocation_id", "task_id"):
            with self.assertRaises(ValidationError):
                self.change(self.result, **{key: uuid4()})

    def test_distinct_decisions_and_dates(self):
        cancel = DocumentDecision(decision_id="two", intent="cancellation", issue_date=date(2026, 3, 5),
                                  authorization_id="AUTH-811",
                                  passages=(Passage(fields=("intent", "authorization_id", "issue_date"),
                                                    page=self.page),))
        both = self.change(self.interpretation, decisions=(self.decision, cancel))
        restored = DocumentInterpretation.model_validate_json(both.model_dump_json())
        self.assertEqual([d.intent for d in restored.decisions], ["approval", "cancellation"])
        self.assertIsNone(restored.decisions[0].issue_date)
        self.assertIsNone(restored.decisions[1].effective_start_date)
        self.assertIsNone(restored.decisions[1].plan_id)
        with self.assertRaises(ValidationError):
            self.change(both, decisions=(cancel, cancel))

    def test_conditions_and_ambiguity(self):
        for intent in ("denial", "restriction", "ambiguous"):
            item = DocumentDecision(decision_id="a", intent=intent, conditions=("condition",),
                                    limitations=("limit",), uncertainties=("uncertain",),
                                    passages=(Passage(fields=("intent", "conditions", "limitations"),
                                                      page=self.page),))
            doc = self.change(self.interpretation, decisions=(item,), outcome="uncertain")
            with self.assertRaises(ValidationError):
                self.change(self.result, interpretations=(doc,))
            unresolved = self.change(self.result, outcome="unresolved", interpretations=(doc,))
            with self.assertRaises(ValidationError):
                self.review(unresolved)

    def test_field_citations(self):
        with self.assertRaises(ValidationError):
            self.change(self.decision, payer_id="PAY-811")
        with self.assertRaises(ValidationError):
            self.change(self.decision, authorization_id=None)
        with self.assertRaises(ValidationError):
            self.change(self.interpretation, document_id="DOC-812")
        with self.assertRaises(ValidationError):
            self.change(self.result, evidence=(self.doc,))

    def test_coverage(self):
        for pages in ((0,), (2,), (1, 1)):
            with self.assertRaises(ValidationError):
                self.change(self.coverage, pages=pages)
        with self.assertRaises(ValidationError):
            self.change(self.page, page_number=0)
        for change in (dict(document_id="DOC-812"), dict(page_count=2), dict(page_count=2, pages=(2,))):
            with self.assertRaises(ValidationError):
                self.change(self.result, coverage=(self.change(self.coverage, **change),))

    def test_no_model_authority(self):
        for name in ("verified", "human_approval", "verification_status", "reviewer_id", "grounding"):
            with self.assertRaises(ValidationError):
                self.change(self.interpretation, **{name: "verified"})
        fake = self.change(self.decision, passages=(Passage(fields=("intent", "authorization_id"),
                                                           page=self.original),))
        with self.assertRaises(ValidationError):
            self.change(self.interpretation, decisions=(fake,))

    def test_no_clearance(self):
        for change in (dict(evidence_status="complete"), dict(suggested_next_step="A05"),
                       dict(verification_status="verified"), dict(grounding_findings=()),
                       dict(grounding="unsupported"), dict(potential_exposure_cents=1)):
            with self.assertRaises(ValidationError):
                self.change(self.result, **change)
        self.assertEqual(self.result.verification_status, "unverified")

    def test_conflicts(self):
        doc = self.change(self.interpretation, conflicts=("Competing terms",))
        with self.assertRaises(ValidationError):
            self.change(self.result, interpretations=(doc,), outcome="unresolved")
        result = self.change(self.result, evidence_status="conflicting", conflicts=doc.conflicts,
                             outcome="unresolved", interpretations=(doc,), suggested_next_step="clarification")
        self.assertEqual(result.conflicts, doc.conflicts)
        with self.assertRaises(ValidationError):
            self.review(result)

    def test_failure_vs_incomplete(self):
        partial = self.change(self.result, outcome="incomplete_extraction", interpretations=(),
                              coverage=(self.change(self.coverage, pages=(), page_count=None),),
                              evidence=(self.doc,), gaps=("Unavailable pages",), grounding="not_checked",
                              grounding_findings=())
        failure = self.change(partial, outcome="technical_failure", error_code="reader_unavailable",
                              status="failed", suggested_next_step="controlled_error")
        self.assertEqual(partial.status, "succeeded")
        with self.assertRaises(ValidationError):
            self.review(failure)
        with self.assertRaises(ValidationError):
            self.change(failure, error_code=None)
        with self.assertRaises(ValidationError):
            self.review(partial)

    def test_unsupported_interpretation(self):
        result = self.change(self.result, outcome="unsupported_interpretation", grounding="unsupported",
                             gaps=("No support",), suggested_next_step="clarification")
        with self.assertRaises(ValidationError):
            self.review(result)
        self.assertEqual(self.review(result, decision="request_clarification",
                                     verification_status="clarification_required").decision,
                         "request_clarification")

    def test_empty_findings_still_require_review(self):
        doc = self.change(self.interpretation, decisions=(), outcome="no_findings")
        empty = self.change(self.result, interpretations=(doc,), outcome="no_findings", evidence=(self.doc,))
        self.assertEqual(empty.verification_status, "unverified")
        with self.assertRaises(ValidationError):
            self.review(empty, reviewed_pages=())
        self.assertEqual(self.review(empty).decision, "confirm")

    def test_review_binding(self):
        for change in (dict(request_id=uuid4()), dict(result_id=uuid4()), dict(investigation_id=uuid4()),
                       dict(evidence_version=1), dict(investigation_version=4), dict(reviewer_id=""),
                       dict(reviewed_pages=(self.page,)), dict(timestamp=datetime(2026, 1, 1)),
                       dict(reviewed_pages=(self.change(self.original, source_version="2.0"),)),
                       dict(reviewed_pages=(self.change(self.original, excerpt="other"),)),
                       dict(reviewed_pages=(self.change(self.original, source_id="DOC-812"),))):
            with self.subTest(change=change), self.assertRaises(ValidationError):
                self.review(**change)

    def test_review_all_pages_and_documents(self):
        second = self.change(self.doc, source_id="DOC-812")
        task = self.change(self.task, documents=(self.doc, second))
        other = self.change(self.interpretation, document_id="DOC-812",
                            outcome="no_findings", decisions=())
        result = self.change(self.result, task=task, interpretations=(self.interpretation, other),
                             evidence=self.result.evidence + (second,),
                             coverage=(self.coverage, DocumentCoverage(document_id="DOC-812",
                                                                       page_count=2, pages=(1, 2))))
        pages = (self.original, self.change(self.original, source_id="DOC-812"))
        with self.assertRaises(ValidationError):
            self.review(result, reviewed_pages=pages)
        pages += (self.change(pages[1], page_number=2),)
        self.assertEqual(self.review(result, reviewed_pages=pages).verification_status, "verified")

    def test_unchecked_grounding_blocks_confirmation(self):
        result = self.change(self.result, grounding="not_checked", grounding_findings=())
        with self.assertRaises(ValidationError):
            self.review(result)

    def test_corrections_preserve_candidate(self):
        correction = self.change(self.decision, intent="denial", passages=(
            Passage(fields=("intent", "authorization_id"), page=self.original),))
        record = self.review(decision="correct", corrections=(correction,))
        self.assertEqual(record.request.candidate.interpretations[0].decisions[0].intent, "approval")
        self.assertEqual(record.corrections[0].intent, "denial")
        with self.assertRaises(ValidationError):
            self.review(decision="correct", corrections=(self.decision,))
        with self.assertRaises(ValidationError):
            self.review(decision="correct", corrections=(correction, correction))
        with self.assertRaises(ValidationError):
            self.review(decision="reject")
        self.assertEqual(self.review(decision="reject", verification_status="rejected").decision, "reject")

    def test_no_implicit_a03_conversion(self):
        for item in (self.decision, self.interpretation, self.result, self.review()):
            with self.assertRaises(ValidationError):
                A03Task(investigation_id=self.task.investigation_id, investigation_version=3,
                        claim_id=self.task.claim_id, objective="Revalidate", reviewed=(item,))
