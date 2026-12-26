"""Synthetic transport checks only. No source reads or agent invocation."""
import json
import unittest
from dataclasses import replace
from uuid import uuid4

from pydantic import ValidationError

from backend.contracts.a02 import A02Result
from backend.contracts.a03 import A03Result, A03Task, AuthorizationCandidate
from backend.contracts.common import EvidenceReference
from backend.tools.validation import ReviewedEvidence


def row(table, key):
    return EvidenceReference(kind="row", source_version="1.0", source_id=key, table=table)


def candidate(source, status="valid", ref="AUTH-851"):
    return AuthorizationCandidate(source=source, authorization_id=ref, applicability=status,
                                  findings=("Synthetic finding",))


class A03Contracts(unittest.TestCase):
    def setUp(self):
        self.task = A03Task(claim_id="CLM-851", investigation_id=uuid4(), investigation_version=2,
                            parent_invocation_id=uuid4(), objective="Assess applicability")
        self.ids = self.task.model_dump(exclude={"objective", "status", "reviewed", "upstream"})
        self.context = (row("claims", "CLM-851"), row("encounters", "ENC-0851"),
                        row("patients", "PAT-851"))
        self.rules = tuple(EvidenceReference(kind="rule", source_version="1.0", source_id=k)
                           for k in ("BR04", "BR05"))
        self.auth = row("authorizations", "AR-851")
        self.refs = self.context + self.rules + (self.auth,)
        self.doc = row("document_index", "DOC-851")
        self.page = EvidenceReference(kind="page", source_version="1.0", source_id="DOC-851",
                                      page_number=1, excerpt="Synthetic transcription")
        self.review = ReviewedEvidence("DOC-851", 1, "AUTH-851", "MEM-0851", "PAY-851",
                                       "PLAN-851", "MRI", "FAC-851", "2026-01-01",
                                       "2026-12-31", "APPROVED")

    def result(self, **changes):
        values = dict(self.ids, status="succeeded", summary="Synthetic assessment",
                      evidence_status="complete", evidence=self.refs,
                      candidates=(candidate(self.auth),), correspondence_checked=True,
                      authorization_outcome="valid", sufficiency="sufficient",
                      suggested_next_step="A05")
        return A03Result(**(values | changes))

    def test_round_trip(self):
        result = self.result()
        for model in (self.task, result):
            self.assertEqual(type(model).model_validate_json(model.model_dump_json()), model)
        for name, value in self.ids.items():
            if name != "agent_id":
                self.assertEqual(getattr(result, name), value)

    def test_task_fields(self):
        with self.assertRaises(ValidationError):
            A03Task()
        for change in (dict(agent_id="A02"), dict(claim_id="bad"), dict(investigation_version=0),
                       dict(objective=" "), dict(parent_invocation_id=self.task.invocation_id)):
            with self.subTest(change=change), self.assertRaises(ValidationError):
                A03Task(**(self.task.model_dump() | change))

    def test_upstream(self):
        prior = A02Result(investigation_id=self.task.investigation_id, investigation_version=1,
                          task_id=uuid4(), invocation_id=uuid4(), claim_id=self.task.claim_id,
                          status="succeeded", summary="Context", evidence_status="complete",
                          evidence=self.context, business_outcome="authorization_investigation_warranted",
                          suggested_next_step="investigate_authorization")
        task = A03Task(**(self.task.model_dump() | dict(upstream=prior)))
        self.assertEqual(A03Task.model_validate_json(task.model_dump_json()), task)
        for change in (dict(claim_id="CLM-852"), dict(investigation_id=uuid4()),
                       dict(invocation_id=prior.invocation_id)):
            with self.assertRaises(ValidationError):
                A03Task(**(task.model_dump() | change))

    def test_reviewed_transfer(self):
        task = A03Task(**(self.task.model_dump() | dict(reviewed=(self.review,))))
        copy = A03Task.model_validate_json(task.model_dump_json())
        self.assertIsInstance(copy.reviewed[0], ReviewedEvidence)
        self.assertEqual(copy.reviewed, (self.review,))
        for bad in (replace(self.review, page_number=0), replace(self.review, document_id="../"),
                    replace(self.review, member_id=""), self.page.model_copy(update={"origin": "model_extracted"})):
            with self.assertRaises(ValidationError):
                A03Task(**(self.task.model_dump() | dict(reviewed=(bad,))))

    def test_model_origin_cannot_be_relabelled_by_json_parsing(self):
        task = A03Task(**(self.task.model_dump() | dict(reviewed=(self.review,))))
        payload = task.model_dump(mode="json")
        payload["reviewed"][0]["origin"] = "model_extracted"
        with self.assertRaises(ValidationError):
            A03Task.model_validate_json(json.dumps(payload))

    def test_document_only(self):
        result = self.result(evidence=self.context + self.rules + (self.doc, self.page),
                             candidates=(candidate(self.page),))
        self.assertEqual(result.candidates[0].source.page_number, 1)
        with self.assertRaises(ValidationError):
            candidate(self.page.model_copy(update={"origin": "model_extracted"}))

    def test_pending_even_with_approval(self):
        pending = dict(evidence=self.refs + (self.doc,), pending_documents=("DOC-851",),
                       evidence_status="incomplete", authorization_outcome="incomplete",
                       sufficiency="incomplete", suggested_next_step="A04", gaps=("Review page",))
        self.assertEqual(self.result(**pending).suggested_next_step, "A04")
        for change in (dict(pending_documents=()), dict(pending_documents=("DOC-852",)),
                       dict(suggested_next_step="A05"), dict(suggested_next_step="human_clarification")):
            with self.assertRaises(ValidationError):
                self.result(**(pending | change))

    def test_conflicting_same_reference(self):
        other = row("authorizations", "AR-852")
        conflict = dict(evidence=self.refs + (other,), evidence_status="conflicting",
                        candidates=(candidate(self.auth), candidate(other, "invalid")),
                        conflicts=("Status disagreement",), authorization_outcome="conflicting",
                        sufficiency="conflicting", suggested_next_step="human_clarification")
        result = self.result(**conflict)
        self.assertEqual([c.source.source_id for c in result.candidates], ["AR-851", "AR-852"])
        with self.assertRaises(ValidationError):
            self.result(**(conflict | dict(suggested_next_step="A04")))
        conflict.update(evidence=self.refs + (other, self.doc), pending_documents=("DOC-851",),
                        suggested_next_step="A04")
        self.assertEqual(self.result(**conflict).conflicts, ("Status disagreement",))
        with self.assertRaises(ValidationError):
            self.result(**(conflict | dict(conflicts=())))

    def test_missing(self):
        missing = dict(evidence=self.context + self.rules, candidates=(), gaps=("No candidates",),
                       evidence_status="missing", authorization_outcome="not_found",
                       sufficiency="insufficient", suggested_next_step="human_clarification")
        self.assertFalse(self.result(**missing).conflicts)
        for change in (dict(gaps=()), dict(status="failed"), dict(correspondence_checked=False),
                       dict(suggested_next_step="A05"),
                       dict(suggested_next_step="A04"), dict(conflicts=("Conflict",))):
            with self.assertRaises(ValidationError):
                self.result(**(missing | change))

    def test_technical(self):
        failed = dict(status="failed", error_code="source_error", evidence=(), candidates=(),
                      evidence_status="missing", correspondence_checked=False,
                      authorization_outcome="technical_failure", sufficiency="technical_failure",
                      suggested_next_step="controlled_error")
        self.assertEqual(self.result(**failed).status, "failed")
        for change in (dict(status="succeeded"), dict(error_code=None), dict(sufficiency="insufficient"),
                       dict(suggested_next_step="A04")):
            with self.assertRaises(ValidationError):
                self.result(**(failed | change))

    def test_premature_clearance(self):
        for change in (dict(correspondence_checked=False), dict(candidates=()),
                       dict(evidence=self.context+self.rules, candidates=()),
                       dict(evidence=self.context+(self.auth,)), dict(evidence=self.refs+(self.doc,)),
                       dict(evidence=self.refs+(self.page,)), dict(evidence=self.refs[1:]),
                       dict(evidence=self.refs+(row("claims", "CLM-852"),)),
                       dict(candidates=(candidate(self.auth, "invalid"),)),
                       dict(candidates=(candidate(self.auth), candidate(self.auth))),
                       dict(evidence=self.refs+(self.doc, self.page),
                            candidates=(candidate(self.auth), candidate(self.page, ref="AUTH-852"))),
                       dict(gaps=("Missing",)), dict(suggested_next_step="A04"),
                       dict(authorization_outcome="incomplete"), dict(agent_id="A05")):
            with self.subTest(change=change), self.assertRaises(ValidationError):
                self.result(**change)
