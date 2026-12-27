"""WP04F: explicit public calls with disposable stores and invented source rows."""
import json
import sqlite3
import unittest
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

from pydantic import ValidationError

from backend import investigations as inv, reviews, traceability as trace
from backend.contracts import (
    AgentTask, EvaluationCase, EvidenceReference, HumanFeedback, HumanReviewDecision,
    InvestigationState,
)
from backend.tools import sources
from backend.tools.claims import get_claim
from backend.tools.documents import extract_pdf_text
from backend.tools.rules import calculate_exposure, get_payer_rules
from backend.tools.structured import get_authorization, get_encounter, get_patient, find_documents
from backend.tools.validation import (
    get_denial_definition, validate_authorization, validate_recovery_option,
)
from evaluation.scoring import Criteria, Facts, Observation, evaluate
from tests.unit.test_documents_rules import fixture_pdf


ACTION = "mock_corrected_claim"
BASELINE = Path(__file__).resolve().parents[2] / "evaluation/golden_set_v1.json"
SOURCE = """
CREATE TABLE patients(patient_id, first_name, last_name, date_of_birth, member_id, payer_id, plan_id);
INSERT INTO patients VALUES ('PAT-851','Demo','Only','1990-01-01','MEM-8851','PAY-001','PLAN-001');
CREATE TABLE encounters(encounter_id, patient_id, encounter_type, service_date, procedure_code,
 procedure_description, provider_id, facility_id, department, encounter_status);
INSERT INTO encounters VALUES ('ENC-8851','PAT-851','OUTPATIENT','2027-03-02','MRI-BRAIN-WO',
 'Test','F','FAC-001','Test','COMPLETED');
CREATE TABLE claims(claim_id, encounter_id, member_id, payer_id, procedure_code, service_date,
 facility_id, billed_amount_cents, expected_payment_cents, authorization_reference,
 submission_date, claim_status);
INSERT INTO claims VALUES ('CLM-851','ENC-8851','MEM-8851','PAY-001','MRI-BRAIN-WO',
 '2027-03-02','FAC-001',91234,67123,NULL,'2027-03-03','TEST');
CREATE TABLE remittances(remittance_id, claim_id, payer_id, adjudication_date, adjudication_status,
 denial_category, payer_message, paid_amount_cents, patient_responsibility_cents);
INSERT INTO remittances VALUES ('REM-851','CLM-851','PAY-001','2027-03-04','DENIED',
 'AUTHORIZATION','Fixture',0,0);
CREATE TABLE authorizations(auth_record_id, authorization_id, member_id, payer_id, plan_id,
 procedure_code, facility_id, effective_start_date, effective_end_date, authorization_status,
 record_timestamp);
INSERT INTO authorizations VALUES ('AR-851','AUTH-8851','MEM-8851','PAY-001','PLAN-001',
 'MRI-BRAIN-WO','FAC-001','2027-03-01','2027-03-03','APPROVED','2027-03-01T00:00:00Z');
CREATE TABLE document_index(document_id, document_type, member_id, payer_id, document_title,
 received_date, file_path, source_system);
INSERT INTO document_index VALUES ('DOC-005','PAYER_POLICY',NULL,'PAY-001','Fixture',
 '2027-01-01','unstructured/DOC-005.pdf','Test');
"""


def initialize():
    inv.initialize()
    trace.initialize()
    reviews.initialize()


def decision(req, refs, outcome="approve", previous=None):
    return HumanReviewDecision(
        investigation_id=req.investigation_id, investigation_version=req.investigation_version,
        evidence_version=req.evidence_version, recommendation_version=req.recommendation_version,
        request_id=req.request_id, review_type=req.review_type, decision=outcome,
        supersedes_id=previous, evidence=refs, reviewer_id="fixture-reviewer",
        timestamp=datetime.now(UTC), reason="Reviewed synthetic source records",
    )


class FoundationTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory())).resolve()
        # Redirect only filesystem roots. All operations and validation use real components.
        self.enterContext(patch.object(inv, "_RUNTIME", root / "runtime"))
        self.enterContext(patch.object(sources, "_ROOT", root))
        self.source = root / "data/sources/healthcare_sources.db"
        self.source.parent.mkdir(parents=True)
        with closing(sqlite3.connect(self.source)) as db:
            db.executescript(SOURCE)
        rules = [dict(id=f"BR{i:02}", name="Fixture", action="Check",
                      condition="adjudication_status=DENIED and denial_category=AUTHORIZATION"
                      if i == 1 else "Fixture") for i in range(1, 10)]
        formula = "max(0, expected_payment_cents - paid_amount_cents)"
        rules[1]["condition"] = formula + " >= 50000"
        registry = root / "data/registries/business_rules.json"
        self.registry = registry
        registry.parent.mkdir()
        registry.write_text(json.dumps(dict(
            version="1.0", rules=rules, min_exposure_cents=50000, policy_id="POL-001",
            exposure_formula=formula,
            policy_document_id="DOC-005", human_approval_required_for_mock_correction=True,
        )), encoding="utf-8")
        policy = root / "data/documents/DOC-005.pdf"
        policy.parent.mkdir()
        policy.write_bytes(fixture_pdf("Synthetic policy POL-001", "Fixture only"))
        initialize()
        self.state = InvestigationState(
            claim_id="CLM-851", investigation_version=1, evidence_version=1,
            evidence_status="missing", gaps=("Awaiting records",), status="pending")
        self.meta = inv.create_investigation(self.state)
        self.key = self.meta.investigation_id
        self.run = self.meta.run_id
        self.case = EvaluationCase(case_id=uuid4(), claim_id=self.state.claim_id, source_version="1.0")

    def event(self, meta, tool=None, parent=None):
        return trace.Record(
            investigation_id=meta.investigation_id, run_id=meta.run_id, task_id=uuid4(),
            invocation_id=uuid4(), attempt_id=uuid4(), parent_invocation_id=parent,
            agent_id="A02", kind="tool" if tool else "runtime", tool_name=tool,
            timestamp=datetime.now(UTC), status="running")

    def test_supported_path(self):
        original = BASELINE.read_bytes()
        parent = self.event(self.meta)
        trace.append(parent)
        child = self.event(self.meta, "get_claim", parent.invocation_id)
        claim = trace.trace_tool(child).claim
        payment, = trace.trace_tool(
            self.event(self.meta, "get_remittance", parent.invocation_id)).matches
        trace.append(parent.model_copy(update=dict(event_id=uuid4(), status="succeeded",
                                                   timestamp=datetime.now(UTC))))
        events = trace.timeline(self.key, self.run)
        children = trace.timeline(self.key, self.run, children_of=parent.invocation_id)
        self.assertEqual(children, events[1:-1])
        self.assertEqual(len(children), 4)
        self.assertTrue(all(e.parent_task_id == parent.task_id for e in children))
        self.assertIsNone(claim.authorization_reference)
        self.assertEqual(get_denial_definition(payment.record.denial_category).rule.id, "BR01")
        patient, = get_patient(claim.member_id).matches
        encounter, = get_encounter(claim.encounter_id).matches
        self.assertEqual(patient.record.patient_id, encounter.record.patient_id)
        self.assertEqual(find_documents(claim.member_id, claim.payer_id).status, "not_found")
        auth, = get_authorization(claim.member_id, claim.payer_id).matches
        self.assertEqual(validate_authorization(claim.claim_id).status, "valid")
        self.assertEqual(validate_recovery_option(claim.claim_id, ACTION).status, "supported")
        amount = calculate_exposure(claim.expected_payment_cents, payment.record.paid_amount_cents)
        page = extract_pdf_text("DOC-005").pages[0]
        refs = children[1].evidence + children[3].evidence + (
            EvidenceReference(kind="row", table="authorizations", source_version="1.0",
                              source_id=auth.evidence.primary_key),
            EvidenceReference(kind="page", source_id=page.document_id, page_number=page.page_number,
                              source_version="1.0", excerpt=page.text.strip()),
        )
        next_state = InvestigationState.model_validate({
            **self.state.model_dump(), "evidence": refs, "evidence_status": "complete",
            "investigation_version": 2, "evidence_version": 2, "recommendation_version": 1,
            "expected_payment_cents": claim.expected_payment_cents,
            "paid_amount_cents": payment.record.paid_amount_cents,
            "potential_exposure_cents": amount.potential_exposure_cents, "gaps": (),
            "status": "blocked", "review_status": "approval_pending",
        })
        inv.save_state(self.key, next_state, expected_version=1)
        request = reviews.create_request(self.key, expected_version=2, review_type="recovery_approval",
                                         proposed_action=ACTION, trace_event_id=children[1].event_id)
        original_registry = self.registry.read_bytes()
        inconsistent = dict(json.loads(original_registry), min_exposure_cents=0)
        self.registry.write_text(json.dumps(inconsistent), encoding="utf-8")
        with self.assertRaisesRegex(reviews.ReviewError, "Deterministic validation"):
            reviews.record_decision(decision(request, refs), reviewer_role="analyst")
        self.registry.write_bytes(original_registry)
        saved = reviews.record_decision(decision(request, refs), reviewer_role="analyst")
        did = saved.decision.decision_id
        feedback = HumanFeedback(
            decision_id=did, investigation_id=self.key, investigation_version=2,
            evidence_version=2, recommendation_version=1, reviewer_id="synthetic-peer",
            timestamp=datetime.now(UTC), comment="Check formatting", evidence=refs)
        candidate = reviews.record_feedback(feedback, feedback_type="correction",
                                            reviewer_role="peer", reason="Fixture only")
        initialize()
        initialize()
        state = inv.get_state(self.key)
        self.assertEqual(inv.get_investigation(self.key).current_version, 2)
        self.assertEqual(inv.get_history(self.key), (self.state, next_state))
        self.assertEqual(trace.timeline(self.key, self.run), events)
        self.assertEqual(reviews.get_decision(did), saved)
        self.assertEqual(reviews.get_request(request.request_id), request)
        self.assertEqual(reviews.feedback_history(did), (candidate,))
        self.assertEqual(candidate.feedback.status, "candidate")
        self.assertEqual(BASELINE.read_bytes(), original)
        self.assertEqual(state.evidence, refs)
        self.assertEqual(request.trace_event_id, children[1].event_id)
        expected = Facts(
            exposure_cents=67123, approval_current=True,
            structured_evidence=tuple(EvidenceReference(kind="row", source_version="1.0",
                table=table, source_id=key) for table, key in (
                    ("claims", "CLM-851"), ("remittances", "REM-851"), ("authorizations", "AR-851"))),
            document_evidence=(EvidenceReference(kind="page", source_id="DOC-005",
                source_version="1.0", page_number=1, excerpt="Synthetic policy POL-001"),),
            executed_tools=("get_claim", "get_remittance"))
        actual = Facts(exposure_cents=state.potential_exposure_cents,
                       approval_current=saved.decision.decision == "approve" and reviews.is_current(did),
                       structured_evidence=state.evidence[:3], document_evidence=state.evidence[3:],
                       executed_tools=tuple(e.tool_name for e in children if e.status == "succeeded"))
        score = evaluate(Criteria(case=self.case, expected=expected, critical=("executed_tools",)),
                         Observation(case=self.case, run_id=self.run, invocation_id=parent.invocation_id,
                                     mode="synthetic", execution="completed", facts=actual))
        self.assertEqual(score.result.outcome, "PASS")
        self.assertEqual(score.result.run_id, self.run)
        # A revised recommendation needs an explicit new decision.
        inv.save_state(self.key, next_state.model_copy(update={
            "investigation_version": 3, "recommendation_version": 2}), expected_version=2)
        self.assertFalse(reviews.is_current(did))
        renewed = reviews.create_request(self.key, expected_version=3,
            review_type="recovery_approval", proposed_action=ACTION)
        latest = reviews.record_decision(decision(renewed, refs, previous=did), reviewer_role="analyst")
        self.assertTrue(reviews.is_current(latest.decision.decision_id))
        self.assertEqual(reviews.history(self.key), (saved, latest))

    def test_governance_failure(self):
        with closing(sqlite3.connect(self.source)) as db:
            db.execute("""INSERT INTO authorizations SELECT 'AR-852',authorization_id,member_id,
                payer_id,plan_id,procedure_code,facility_id,effective_start_date,effective_end_date,
                'CANCELLED',record_timestamp FROM authorizations""")
            db.commit()
        lookup = self.event(self.meta, "get_claim")
        claim = trace.trace_tool(lookup).claim
        self.assertEqual(validate_authorization(claim.claim_id).status, "conflicting")
        self.assertEqual(validate_recovery_option(claim.claim_id, ACTION).status, "clarification_required")
        refs = tuple(EvidenceReference(kind="row", source_version=m.evidence.version,
                                       table=m.evidence.table, source_id=m.evidence.primary_key)
                     for m in get_authorization(claim.member_id, claim.payer_id).matches)
        self.assertEqual(len(refs), 2)
        state = self.state.model_copy(update=dict(
            investigation_version=2, evidence_version=2, recommendation_version=1,
            evidence_status="conflicting", evidence=refs, conflicts=("Opposing statuses",),
            gaps=("Precedence unknown",), review_status="clarification_pending"))
        inv.save_state(self.key, state, expected_version=1)
        initialize()
        request = reviews.create_request(self.key, expected_version=2, review_type="evidence_clarification")
        clarification = reviews.record_decision(decision(request, refs, "clarify"), reviewer_role="analyst")
        action = reviews.create_request(self.key, expected_version=2, review_type="recovery_approval",
                                        proposed_action=ACTION)
        with self.assertRaises(reviews.ReviewError):
            reviews.record_decision(decision(action, refs), reviewer_role="analyst")
        self.assertEqual(reviews.history(self.key), (clarification,))
        self.assertEqual(inv.get_state(self.key), state)
        self.assertIsNone(inv.get_state(self.key).paid_amount_cents)
        self.assertIsNone(calculate_exposure(500, None).potential_exposure_cents)
        approved = any(item.decision.decision == "approve" and reviews.is_current(item.decision.decision_id)
                       for item in reviews.history(self.key))
        # Evaluate a deliberately invalid synthetic assertion of readiness.
        report = evaluate(Criteria(case=self.case, expected=Facts(approval_current=True)),
                          Observation(case=self.case, run_id=self.run, invocation_id=lookup.invocation_id,
                                      mode="synthetic", execution="completed",
                                      facts=Facts(approval_current=approved)))
        self.assertEqual(report.result.outcome, "FAIL")
        self.assertEqual(report.result.critical_failures, ("approval_current",))

    def test_isolated_retry(self):
        other = inv.create_investigation(InvestigationState(
            claim_id="CLM-852", investigation_version=1, evidence_version=1,
            status="pending", evidence_status="missing"))
        self.assertEqual(trace.trace_tool(self.event(other, "get_claim")).status, "not_found")
        previous = trace.timeline(other.investigation_id, other.run_id)
        self.assertEqual(previous[-1].status, "succeeded")
        self.assertEqual(previous[-1].outcome, "not_found")
        attempt = self.event(self.meta, "get_claim")
        with patch.object(sources, "_ROOT", self.source.parent / "absent"):
            self.assertEqual(trace.trace_tool(attempt).status, "technical_failure")
        retry = attempt.model_copy(update=dict(event_id=uuid4(), attempt_id=uuid4()))
        self.assertEqual(trace.trace_tool(retry).status, "ok")
        initialize()
        events = trace.timeline(self.key, self.run, invocation_id=attempt.invocation_id)
        self.assertEqual([e.status for e in events], ["running", "failed", "running", "succeeded"])
        self.assertEqual(events[1].outcome, "technical_failure")
        self.assertEqual(trace.timeline(other.investigation_id, other.run_id), previous)
        with self.assertRaises(trace.RejectedEvent):
            trace.timeline(other.investigation_id, other.run_id, invocation_id=attempt.invocation_id)
        with self.assertRaises(reviews.ReviewError):
            reviews.create_request(other.investigation_id, expected_version=1,
                review_type="evidence_clarification", trace_event_id=events[1].event_id)
        self.assertEqual(inv.get_state(other.investigation_id).claim_id, "CLM-852")

    def test_failed_writes_preserve_history(self):
        with self.assertRaises(ValidationError):
            AgentTask(investigation_id=self.key, investigation_version=1, agent_id="A03",
                      objective="Synthetic check", claim_id=self.state.claim_id, expected_answer="forbidden")
        start = self.event(self.meta)
        trace.append(start)
        with self.assertRaises(trace.RejectedEvent):
            trace.append(start)
        with self.assertRaises(ValidationError):
            inv.save_state(self.key, self.state.model_copy(update=dict(
                investigation_version=2, evidence_status="complete")), expected_version=1)
        with self.assertRaises(inv.VersionConflict):
            inv.save_state(self.key, self.state, expected_version=2)
        initialize()
        self.assertEqual(trace.timeline(self.key, self.run), (start,))
        self.assertEqual(inv.get_history(self.key), (self.state,))
        self.assertFalse(reviews.history(self.key))


class FrozenSmoke(unittest.TestCase):
    def test_read_only_locators(self):
        result = get_claim("CLM-001")
        self.assertEqual(result.status, "ok")
        self.assertEqual((result.evidence.table, result.evidence.primary_key),
                         ("claims", result.claim.claim_id))
        claim = result.claim
        encounter, = get_encounter(claim.encounter_id).matches
        patient, = get_patient(claim.member_id).matches
        self.assertEqual(encounter.record.patient_id, patient.evidence.primary_key)
        rule, = get_payer_rules("BR05").rules
        self.assertEqual((rule.id, rule.version), ("BR05", "1.0"))
        page = extract_pdf_text("DOC-005").pages[0]
        self.assertEqual((page.document_id, page.page_number), ("DOC-005", 1))
        self.assertTrue(page.text.strip())
