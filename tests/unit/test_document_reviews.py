"""Simulated attestations only. No owner review or persistent application data."""
import unittest
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

from backend import document_reviews as reviews, investigations as runtime
from backend.agents import a04_grounding as grounding
from backend.agents.a04 import investigate_documents
from backend.agents.a04_model import Simulation, SimulatedReply
from backend.contracts.a04 import DocumentInterpretation, DocumentReviewDecision
from backend.contracts.common import EvidenceReference, InvestigationState
from backend.tools import sources
from backend.tools.documents import Extraction
from tests.unit.test_a04_grounding import A, candidate, decision, page, task

TEXT = "Prior AUTH-111. Approved reference AUTH-222"
CONTEXT = "Review the attached terms."
PDF = b"synthetic fixture bytes"
FULL = reviews.Attestation(originals_inspected=True, accuracy_checked=True,
                           completeness_checked=True, gaps=())


def original(n, text):
    return EvidenceReference(kind="page", source_id=A, source_version="1.0",
                             page_number=n, excerpt=text)


def correction(value="AUTH-222", excerpt=TEXT, **changes):
    d = decision(excerpt, intent="approval", authorization_id=value, **changes)
    p = d.passages[0].model_copy(update={"page": original(1, excerpt)})
    return d.model_copy(update={"passages": (p,)})


class ReviewTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(patch.object(runtime, "_RUNTIME", root / "runtime"))
        self.enterContext(patch.object(sources, "_ROOT", root))
        self.pdf = root / "data/documents/DOC-001.pdf"
        self.pdf.parent.mkdir(parents=True)
        self.pdf.write_bytes(PDF)
        self.enterContext(patch.dict(grounding._SHA256, {A: sha256(PDF).hexdigest().upper()}))
        self.extract = self.enterContext(patch.object(grounding, "extract_pdf_text", return_value=Extraction(
            "ok", (page(text=TEXT), page(A, 2, CONTEXT)))))
        runtime.initialize()
        reviews.initialize()
        self.task = task(A).model_copy(update={"investigation_version": 1})
        self.state = InvestigationState(investigation_id=self.task.investigation_id,
                                        investigation_version=1, evidence_version=2,
                                        claim_id=self.task.claim_id, status="running", evidence_status="missing")
        runtime.create_investigation(self.state)
        self.pages = (original(1, TEXT), original(2, CONTEXT))
        self.open_candidate(candidate(decision(TEXT, intent="approval", authorization_id="AUTH-111")))

    def open_candidate(self, item):
        self.result = investigate_documents(self.task, simulation=Simulation((SimulatedReply(item.model_dump_json()),)))
        self.req = reviews.create_request(self.result, evidence_version=2).request

    def review(self, action="confirm", **changes):
        status = {"reject": "rejected", "request_clarification": "clarification_required"}
        fields = dict(request=self.req, request_id=self.req.request_id, result_id=self.result.result_id,
                      investigation_id=self.state.investigation_id, investigation_version=1,
                      evidence_version=2, reviewer_id="simulated", timestamp=datetime.now(UTC),
                      rationale="Synthetic source review", decision=action, reviewed_pages=self.pages,
                      verification_status=status.get(action, "verified"))
        return DocumentReviewDecision(**(fields | changes))

    def test_packet(self):
        packet, prepared = reviews.inspect_request(self.req.request_id)
        self.assertEqual(packet.request.candidate, self.result)
        self.assertEqual(packet.sources[0].pdf_sha256, sha256(PDF).hexdigest().upper())
        self.assertEqual(prepared.documents[0].pages[1].text, CONTEXT)
        self.assertEqual(reviews.original_pdf(self.req.request_id, A), PDF)
        with self.assertRaises(ValueError):
            reviews.original_pdf(self.req.request_id, "../DOC-002.pdf")

    def test_confirm(self):
        self.assertIsNone(reviews.current_decision(self.req.request_id))
        r = reviews.record_decision(self.review(), FULL)
        self.assertEqual(r.decision.verification_status, "verified")
        self.assertEqual(r.decision.request.candidate.verification_status, "unverified")
        self.assertEqual(reviews.current_decision(self.req.request_id), r)
        self.assertEqual(runtime.get_history(self.state.investigation_id), (self.state,))

    def test_correction(self):
        r = reviews.record_decision(self.review("correct", corrections=(correction(),)), FULL)
        self.assertEqual(r.decision.corrections[0].authorization_id, "AUTH-222")
        self.assertEqual(r.decision.request.candidate.interpretations[0].decisions[0].authorization_id, "AUTH-111")
        self.assertEqual(r.decision.corrections[0].passages[0].page.origin, "source")

    def test_bad_corrections(self):
        for change in (correction("AUTH-999"), correction("AUTH-22"), correction(label="unknown"),
                       correction(limitations=("unsupported",)), correction(excerpt="Invented AUTH-222")):
            with self.assertRaises(ValueError):
                pages = self.pages + (change.passages[0].page,)
                reviews.record_decision(self.review("correct", corrections=(change,), reviewed_pages=pages), FULL)
        self.assertIsNone(reviews.current_decision(self.req.request_id))

    def test_reject(self):
        r = reviews.record_decision(self.review("reject"), FULL)
        self.assertEqual(r.decision.verification_status, "rejected")

    def test_omission(self):
        later = "Cancellation effective date missing. Restriction applies."
        self.extract.return_value = Extraction("ok", (page(text=TEXT), page(A, 2, later)))
        self.pages = (original(1, TEXT), original(2, later))
        self.open_candidate(candidate(decision(TEXT, intent="approval")))
        for gap in ("Missing cancellation on later page", "Omitted restriction"):
            with self.assertRaises(ValueError):
                reviews.record_decision(self.review(), FULL.model_copy(update={"gaps": (gap,)}))
        a = FULL.model_copy(update={"gaps": ("New candidate needed for omitted cancellation",)})
        r = reviews.record_decision(self.review("request_clarification"), a)
        self.assertEqual(r.attestation.gaps, a.gaps)
        self.assertEqual(r.decision.verification_status, "clarification_required")

    def test_preserve_restrictions(self):
        restricted = "Approved AUTH-111 only on weekdays"
        self.extract.return_value = Extraction("ok", (page(text=TEXT), page(A, 2, restricted)))
        self.pages = (original(1, TEXT), original(2, restricted))
        self.open_candidate(candidate(decision(restricted, number=2, intent="approval",
                                               authorization_id="AUTH-111", limitations=("only on weekdays",))))
        with self.assertRaisesRegex(ValueError, "material fields"):
            reviews.record_decision(self.review("correct", corrections=(correction(),)), FULL)

    def test_collision(self):
        self.open_candidate(candidate(decision(TEXT, intent="approval", authorization_id="AUTH-111"),
                                      decision(TEXT, label="other", intent="denial", authorization_id="AUTH-222")))
        with self.assertRaisesRegex(ValueError, "conflicting reference"):
            reviews.record_decision(self.review("correct", corrections=(correction(),)), FULL)

    def test_stale_pending_request(self):
        pending = self.review()
        self.open_candidate(candidate(decision(TEXT, intent="denial")))
        with self.assertRaises(reviews.StaleReview):
            reviews.record_decision(pending, FULL)

    def test_missing_document(self):
        self.pdf.unlink()
        with self.assertRaises(reviews.StaleReview):
            reviews.record_decision(self.review(), FULL)

    def test_empty(self):
        self.open_candidate(DocumentInterpretation(document_id=A, source_version="1.0", outcome="no_findings"))
        with self.assertRaises(ValueError):
            self.review()
        a = FULL.model_copy(update={"gaps": ("No material citation available",)})
        r = reviews.record_decision(self.review("request_clarification"), a)
        self.assertTrue(r.attestation.completeness_checked)
        self.assertEqual(r.decision.verification_status, "clarification_required")

    def test_ambiguity(self):
        self.open_candidate(candidate(decision(TEXT)))
        a = FULL.model_copy(update={"ambiguity_confirmed": True, "gaps": ("Ambiguous reference",)})
        r = reviews.record_decision(self.review("request_clarification"), a)
        self.assertTrue(r.attestation.ambiguity_confirmed)
        self.assertEqual(r.decision.request.candidate.outcome, "unresolved")

    def test_conflict(self):
        self.open_candidate(candidate(decision(TEXT, intent="approval"), conflicts=("Competing denial",)))
        with self.assertRaises(ValueError):
            self.review()
        r = reviews.record_decision(self.review("reject"), FULL)
        self.assertEqual(r.decision.request.candidate.conflicts, ("Competing denial",))

    def test_coverage(self):
        for key in ("accuracy_checked", "completeness_checked", "originals_inspected"):
            with self.assertRaises(ValueError):
                reviews.record_decision(self.review(), FULL.model_copy(update={key: False}))
        with self.assertRaises(ValueError):
            self.review(reviewed_pages=self.pages[:1])
        with self.assertRaises(ValueError):
            reviews.record_decision(self.review(reviewed_pages=(self.pages[0], original(2, "invented"))), FULL)

    def test_undeclared_page(self):
        c = self.result.coverage[0].model_copy(update={"page_count": 1, "pages": (1,)})
        self.result = self.result.model_copy(update={"coverage": (c,), "result_id": uuid4()})
        self.req = reviews.create_request(self.result, evidence_version=2).request
        with self.assertRaises(ValueError):
            reviews.record_decision(self.review(reviewed_pages=self.pages[:1]), FULL)

    def test_forged_target(self):
        for key in ("request_id", "investigation_id", "result_id"):
            with self.assertRaises(ValueError):
                reviews.record_decision(self.review().model_copy(update={key: uuid4()}), FULL)
        forged = self.req.model_copy(update={"candidate": self.result.model_copy(update={"summary": "altered"})})
        with self.assertRaises(ValueError):
            reviews.record_decision(self.review(request=forged), FULL)
        with self.assertRaises(ValueError):
            reviews.record_decision(self.review("reject").model_copy(update={"verification_status": "verified"}), FULL)

    def test_manufactured_grounding(self):
        self.open_candidate(candidate(decision("fabrication", intent="approval")))
        self.result = self.result.model_copy(update={"result_id": uuid4(), "grounding": "supported",
                                                    "outcome": "candidate"})
        self.req = reviews.create_request(self.result, evidence_version=2).request
        with self.assertRaises(ValueError):
            reviews.record_decision(self.review("correct", corrections=(correction(),)), FULL)

    def test_stale_state(self):
        with self.assertRaises(ValueError):
            reviews.create_request(self.result, evidence_version=3)
        updated = self.state.model_copy(update={"investigation_version": 2, "evidence_version": 3})
        runtime.save_state(self.state.investigation_id, updated, expected_version=1)
        with self.assertRaises(reviews.StaleReview):
            reviews.record_decision(self.review(), FULL)

    def test_changed_sources(self):
        self.extract.return_value = Extraction("ok", (page(text=TEXT), page(A, 2, "Changed")))
        with self.assertRaises(reviews.StaleReview):
            reviews.record_decision(self.review(), FULL)
        self.pdf.write_bytes(b"changed")
        with self.assertRaises(reviews.StaleReview):
            reviews.inspect_request(self.req.request_id)

    def test_duplicate(self):
        reviews.record_decision(self.review(), FULL)
        with self.assertRaises(ValueError):
            reviews.record_decision(self.review("reject"), FULL)
        with self.assertRaises(ValueError):
            reviews.create_request(self.result, evidence_version=2)

    def test_history(self):
        first = reviews.record_decision(self.review(), FULL)
        self.open_candidate(candidate(decision(TEXT, intent="denial")))
        with self.assertRaises(reviews.StaleReview):
            reviews.current_decision(first.decision.request_id)
        second = reviews.record_decision(self.review("reject"), FULL)
        runtime.initialize()
        reviews.initialize()
        self.assertEqual(reviews.history(self.state.investigation_id), (first, second))
        self.assertEqual(reviews.current_decision(self.req.request_id), second)


if __name__ == "__main__":
    f = ReviewTests("test_correction")
    try:
        f.setUp()
        packet, prepared = reviews.inspect_request(f.req.request_id)
        print("SIMULATED reviewer and candidate | synthetic source", packet.sources[0].logical_path,
              "| pages", len(prepared.documents[0].pages), "| fixture bytes", len(reviews.original_pdf(f.req.request_id, A)))
        record = reviews.record_decision(f.review("correct", corrections=(correction(),)), FULL)
        print("Original", packet.request.candidate.interpretations[0].decisions[0].authorization_id,
              "| correction", record.decision.corrections[0].authorization_id,
              "| transcription", record.decision.verification_status, "| evidence", record.decision.evidence_version)
        f.open_candidate(candidate(decision(TEXT)))
        with f.assertRaises(reviews.StaleReview):
            reviews.current_decision(record.decision.request_id)
        print("Stale reuse rejected | no authorization or recovery decision")
    finally:
        f.doCleanups()
