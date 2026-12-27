"""Independent frozen-source assertions against disposable, synthetic execution histories."""
import json
import sqlite3
import unittest
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from backend import investigations as states, traceability as trace
from backend.tools import evidence_package as t
from backend.tools.rules import Exposure
from backend.traceability import tools as audit
from tests.integration import test_case_evidence as fixtures


class PackageTests(unittest.TestCase):
    def setUp(self):
        self.f = fixtures.CaseReads()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()

    def read(self, **overrides):
        return t.assemble_evidence_package(self.f.request.model_copy(update=overrides), parent=self.f.parent)

    def test_structured_001(self):
        self.f.seed()
        result = self.read()
        self.assertEqual(result.status, "complete", result.reason)
        p = result.package
        self.assertNotIn("MEM-", p.model_dump_json())
        with closing(sqlite3.connect("file:data/sources/healthcare_sources.db?mode=ro&immutable=1",
                                     uri=True)) as db:
            expected, = db.execute("""SELECT c.billed_amount_cents,c.expected_payment_cents,r.paid_amount_cents,
                r.remittance_id,c.encounter_id,e.patient_id,a.auth_record_id,a.authorization_id,
                a.authorization_status,a.effective_start_date,a.effective_end_date
                FROM claims c JOIN remittances r USING(claim_id,payer_id)
                JOIN encounters e USING(encounter_id)
                JOIN authorizations a ON a.member_id=c.member_id AND a.payer_id=c.payer_id
                WHERE c.claim_id='CLM-001'""")
        f = p.financial
        self.assertEqual((f.billed_cents,f.expected_payment_cents,f.paid_amount_cents),expected[:3])
        self.assertEqual(f.reconciled_cents,max(0,expected[1]-expected[2]))
        self.assertEqual({r.source_id for r in p.claim.rows},{"CLM-001",*expected[3:6]})
        record, = p.authorization.records
        self.assertEqual((record.source.source_id,record.authorization_id,record.approval_status,
                          str(record.effective_start),str(record.effective_end)),expected[6:])
        self.assertEqual((p.claim.frozen_source.adjudication_status,p.claim.frozen_source.denial_category),
                         ("DENIED","AUTHORIZATION"))
        self.assertIsNone(p.authorization.submitted_reference)
        self.assertEqual([r.id for r in p.policy.rules],[f"BR{i:02}" for i in range(1,10)])
        self.assertEqual((p.policy.policy_id,p.policy.policy_version,p.policy.original.source_id,
                          p.policy.original.page_number),("POL-001","1.0","DOC-005",1))
        self.assertIn("A reviewer must approve any mock correction.",p.policy.original.excerpt)
        self.assertEqual(p.policy.validation_status,"supported")
        self.assertTrue(p.policy.human_approval_required and p.governance.simulation_only)
        self.assertEqual((p.governance.investigation_id,p.governance.state_version,
                          p.governance.evidence_version),(self.f.key,3,9))

    def blocked(self, n, **kwargs):
        self.f.seed(n,**kwargs)
        with patch.object(t,"validate_recovery_option") as validator:
            result = self.read()
            validator.assert_not_called()
        self.assertEqual(result.status,"blocked",result.reason)
        self.assertEqual(result.package.policy.validation_status,"not_evaluated")
        self.assertTrue(result.package.policy.human_approval_required)
        return result.package

    def test_reviewed_002(self):
        p = self.blocked(2,reviewed=True)
        self.assertIn("reviewed_context_only",p.governance.limitations)
        a = p.authorization.persisted
        self.assertEqual((a.candidates[0].source.source_id,a.candidates[0].source.page_number),("DOC-001",1))
        self.assertEqual(tuple(x.value for x in a.review_binding.statements),
                         (fixtures.SUB,fixtures.PAY,fixtures.TRAIN,fixtures.WARN))
        self.assertEqual([x.passage_indices for x in a.review_binding.statements],[(3,),(3,),(4,),(5,)])
        self.assertTrue(p.governance.stages[1].gaps)

    def test_historical_002(self):
        self.assertIsNone(self.blocked(2).authorization.persisted.review_binding)

    def test_incomplete_005(self):
        p = self.blocked(5)
        self.assertEqual(p.authorization.persisted.pending_documents,("DOC-002",))
        self.assertTrue(p.governance.stages[-1].gaps)

    def test_unresolved_007(self):
        p = self.blocked(7)
        self.assertEqual(p.authorization.persisted.pending_documents,("DOC-004",))
        self.assertEqual(p.authorization.records[0].source.source_id,"AR-004")
        self.assertIsNone(p.authorization.persisted.applicable_id)

    def test_conflict_008(self):
        p = self.blocked(8)
        self.assertEqual({(r.source.source_id,r.approval_status) for r in p.authorization.records},
                         {("AR-005","APPROVED"),("AR-006","CANCELLED")})
        self.assertTrue(p.governance.stages[-1].conflicts)
        self.assertIsNone(p.authorization.persisted.applicable_id)

    def test_paid_009(self):
        p = self.blocked(9,stop=2)
        self.assertIsNone(p.authorization.persisted)
        self.assertEqual(p.claim.frozen_source.adjudication_status,"PAID")
        self.assertEqual(p.financial.reconciled_cents,0)

    def test_identity_and_versions(self):
        self.f.seed()
        for field, value in [("expected_claim_id","CLM-002"),("investigation_id",uuid4()),
                             ("expected_state_version",1),("evidence_version",None),
                             ("evidence_version",8),("evidence_version",True),
                             ("a02_invocation_id",uuid4()),("a03_invocation_id",uuid4()),
                             ("a03_result_id",uuid4()),("action","appeal")]:
            with self.subTest(field=field,value=value):
                result = self.read(**{field:value})
                self.assertEqual(result.status,"rejected")
                self.assertIsNone(result.package)

    def test_missing_assessment(self):
        self.f.seed(stop=2)
        result = self.read()
        self.assertEqual(result.reason,"missing_a03")
        self.assertIsNone(result.package.authorization.persisted)

    def test_unverified_patient(self):
        self.f.seed(fault="patient")
        self.assertIsNone(self.read().package)

    def test_concurrent_state_change(self):
        self.f.seed()
        read = t.calculate_exposure
        def change(*args):
            states.save_state(self.f.key,self.f.state.model_copy(update={"investigation_version":4}),
                              expected_version=3)
            return read(*args)
        with patch.object(t,"calculate_exposure",side_effect=change):
            result = self.read()
            self.assertEqual(result.status,"rejected")
            self.assertIsNone(result.package)

    def test_concurrent_trace(self):
        self.f.seed()
        read = t.calculate_exposure
        def change(*args):
            self.f.start("A05","runtime")
            return read(*args)
        with patch.object(t,"calculate_exposure",side_effect=change):
            result = self.read()
            self.assertEqual(result.status,"technical_failure")
            self.assertIsNone(result.package)

    def test_financial_disagreement(self):
        self.f.seed()
        for amount in (Exposure("ok",79999),Exposure("missing_input"),Exposure("invalid_input")):
            with self.subTest(amount=amount), patch.object(t,"calculate_exposure",return_value=amount), \
                    patch.object(t,"validate_recovery_option") as check:
                result = self.read()
                check.assert_not_called()
                self.assertEqual(result.status,"blocked")
                self.assertIsNone(result.package.financial.reconciled_cents)
                self.assertEqual(result.package.financial.saved_exposure_cents,80000)
                self.assertEqual(result.package.financial.recalculated_cents,amount.potential_exposure_cents)

    def test_malformed_amounts(self):
        self.f.seed()
        for amount in (Exposure("ok",True),Exposure("ok",80000.0),Exposure("ok",-1),
                       Exposure("ok",None),Exposure("ok",80000,"EUR")):
            with self.subTest(amount=amount),patch.object(t,"calculate_exposure",return_value=amount):
                self.assertIsNone(self.read().package)

    def test_missing_optional_billed_amount(self):
        self.f.seed()
        result = t.get_claim("CLM-001")
        with patch.object(t,"get_claim",return_value=replace(result,claim=replace(
                result.claim,billed_amount_cents=None))):
            answer = self.read()
        self.assertEqual(answer.status,"complete")
        self.assertIsNone(answer.package.financial.billed_cents)

    def test_source_substitution(self):
        self.f.seed()
        claim = t.get_claim("CLM-001")
        for change in (dict(member_id="MEM-0002"),dict(payer_id="PAY-002"),
                       dict(encounter_id="ENC-1002"),dict(expected_payment_cents=None)):
            with self.subTest(change=change),patch.object(t,"get_claim",return_value=replace(
                    claim,claim=replace(claim.claim,**change))):
                self.assertIsNone(self.read().package)

    def test_rule_identity(self):
        self.f.seed()
        x = t.get_payer_rules()
        for rules in (x.rules[:-1],x.rules+x.rules[:1],(replace(x.rules[0],version="2.0"),)+x.rules[1:]):
            with self.subTest(count=len(rules)),patch.object(t,"get_payer_rules",return_value=replace(x,rules=rules)):
                self.assertIsNone(self.read().package)

    def test_policy_locator_and_text(self):
        self.f.seed()
        pages = t.extract_pdf_text("DOC-005")
        page = pages.pages[0]
        for field,value in (("document_id","DOC-002"),("page_number",True),("page_number",2),
                            ("file_path","unstructured/DOC-001.pdf"),("text","POL-001"),
                            ("text",page.text.replace("version 1.0","version 2.0")),
                            ("text",page.text.replace("POL-001","POL-002")),
                            ("text",page.text.replace("Correction route","Other"))):
            with self.subTest(field=field),patch.object(t,"extract_pdf_text",return_value=replace(
                    pages,pages=(replace(page,**{field:value}),))):
                self.assertIsNone(self.read().package)

    def test_validation_references(self):
        self.f.seed()
        r = t.validate_recovery_option("CLM-001","mock_corrected_claim")
        for refs in (r.sources[:-1],r.sources+("DOC-005.pdf p.1 POL-001",),
                     r.sources[:-1]+("DOC-005.pdf p.2 POL-001",),
                     tuple(s.replace("REM-001","REM-009") for s in r.sources)):
            with self.subTest(last=refs[-1]),patch.object(t,"validate_recovery_option",return_value=replace(r,sources=refs)):
                self.assertIsNone(self.read().package)
        for change in (dict(human_approval_required=False),dict(validation=None),
                       dict(validation=replace(r.validation,authorization_id="AUTH-OTHER"))):
            with self.subTest(field=next(iter(change))),patch.object(t,"validate_recovery_option",return_value=replace(r,**change)):
                self.assertIsNone(self.read().package)

    def test_business_stops(self):
        self.f.seed()
        r = t.validate_recovery_option("CLM-001","mock_corrected_claim")
        for status in ("unsupported","clarification_required"):
            with self.subTest(status=status),patch.object(t,"validate_recovery_option",return_value=replace(
                    r,status=status,reason="Controlled stop",sources=r.sources[:-1],validation=None)):
                result = self.read()
                self.assertEqual(result.status,"blocked")
                self.assertEqual(result.package.policy.validation_status,status)
                self.assertIsNone(result.package.policy.original)

    def test_superseded_document(self):
        self.f.seed(2,reviewed=True)
        with states._transaction(write=True) as db:
            db.execute("INSERT INTO document_requests(request_id,result_id,investigation_id,version,payload) VALUES (?,?,?,?,?)",
                       (str(uuid4()),str(uuid4()),str(self.f.key),4,"{}"))
        self.assertIsNone(self.read().package)

    def test_repeatability_and_read_only(self):
        self.f.seed()
        def business():
            with states._transaction() as db:
                return [s for s in db.iterdump() if "trace_events" not in s]
        before = business()
        first, second = self.read(), self.read()
        self.assertEqual(first.package,second.package)
        self.assertEqual(first.status,"complete")
        self.assertNotEqual(first.attempt_id,second.attempt_id)
        self.assertEqual(before,business())
        self.assertEqual([e.tool for e in first.events],["get_case_evidence","get_claim",
            "get_authorization","get_payer_rules","calculate_exposure","validate_recovery_option",
            "extract_pdf_text","get_case_evidence","assemble_evidence_package"])
        events = trace.timeline(self.f.key,self.f.meta.run_id,children_of=self.f.parent.invocation_id)
        self.assertEqual(len(events),36)
        for link in first.events:
            pair = [e for e in events if e.attempt_id == link.attempt_id]
            self.assertEqual([e.event_id for e in pair],[link.start,link.terminal])
            self.assertTrue(all(e.invocation_id == link.invocation_id for e in pair))
        receipt = (self.f.root/f"t05-{first.attempt_id}-end.json").read_text()
        self.assertEqual(json.loads(receipt)["events"],first.model_dump(mode="json")["events"])
        self.assertNotIn("CLM-",receipt)
        self.assertNotIn("Correction route",str(events))

    def test_supplemental_exclusion(self):
        self.f.seed()
        original = Path.open
        def guard(path,*args,**kwargs):
            self.assertNotIn("supplemental",path.parts)
            return original(path,*args,**kwargs)
        with patch.object(Path,"open",guard):
            for i in range(1,6):
                self.assertEqual(self.read(experiment_id=f"EXP-{i:02}").status,"rejected")
            self.assertEqual(self.read().status,"complete")

    def test_external_receipt_failure(self):
        self.f.seed()
        original = Path.open
        for phase in ("start","end"):
            def fail(path,*args,**kwargs):
                if path.name.endswith(f"-{phase}.json"):
                    raise OSError
                return original(path,*args,**kwargs)
            with self.subTest(phase=phase),patch.object(Path,"open",fail),self.assertRaises(trace.TraceFailure):
                self.read()

    def test_terminal_failure(self):
        self.f.seed()
        append = audit.append
        def fail(event):
            if event.tool_name == "assemble_evidence_package" and event.status != "running":
                raise trace.TraceFailure
            return append(event)
        with patch.object(audit,"append",side_effect=fail):
            answer = self.read()
        self.assertEqual(answer.status,"technical_failure")
        self.assertIsNone(answer.package)
        self.assertTrue((self.f.root/f"t05-{answer.attempt_id}-end.json").exists())

    def test_missing_original(self):
        self.f.seed()
        extraction = t.extract_pdf_text("DOC-005")
        with patch.object(t,"extract_pdf_text",return_value=replace(
                extraction,status="technical_failure",pages=())):
            answer = self.read()
        self.assertEqual(answer.status,"technical_failure")
        self.assertIsNone(answer.package)
        self.assertEqual(answer.events[-1].outcome,"technical_failure")

    def test_original_dates_and_status(self):
        self.f.seed()
        rows = t.get_authorization("MEM-0001","PAY-001")
        m, = rows.matches
        for change in (dict(effective_end_date="2026-11-30"),dict(authorization_status="CANCELLED"),
                       dict(authorization_id="AUTH-9999"),dict(member_id="MEM-0003")):
            with self.subTest(field=next(iter(change))),patch.object(t,"get_authorization",
                    return_value=replace(rows,matches=(replace(m,record=replace(m.record,**change)),))):
                self.assertIsNone(self.read().package)

    def test_missing_handoff_restriction(self):
        self.f.seed(2,reviewed=True)
        runtime = fixtures.a04_runtime
        binding = runtime.get_review_binding(self.f.key,version=5,
                    invocation_id=self.f.a03.invocation_id,result_id=self.f.rid)
        with patch.object(runtime,"get_review_binding",return_value=binding.model_copy(
                update={"statements":binding.statements[:-1]})), patch.object(t,"validate_recovery_option") as validate:
            result = self.read()
            validate.assert_not_called()
        self.assertIsNone(result.package)
        self.assertEqual(result.status,"rejected")

    def test_review_started_between_reads(self):
        self.f.seed()
        real = t.calculate_exposure
        def changed(*args):
            with states._transaction(write=True) as db:
                db.execute("INSERT INTO review_requests(request_id,investigation_id,version,review_type,payload) VALUES (?,?,?,?,?)",
                           (str(uuid4()),str(self.f.key),3,"evidence_clarification","{}"))
            return real(*args)
        with patch.object(t,"calculate_exposure",side_effect=changed):
            answer = self.read()
        self.assertIsNone(answer.package)
        self.assertEqual(answer.events[-1].outcome,"stale")

    def test_wrong_parent(self):
        self.f.seed()
        for change in (dict(run_id=uuid4()),dict(task_id=uuid4()),dict(invocation_id=uuid4()),
                       dict(investigation_id=uuid4()),dict(agent_id="A03")):
            with self.subTest(change=change):
                answer = t.assemble_evidence_package(self.f.request,parent=self.f.parent.model_copy(update=change))
                self.assertIsNone(answer.package)

    def test_unavailable_rules(self):
        self.f.seed()
        with patch.object(t,"get_payer_rules",side_effect=OSError("simulated outage")):
            result = self.read()
        self.assertEqual(result.status,"technical_failure")
        self.assertIsNone(result.package)
        self.assertEqual(result.events[-1].outcome,"exception")
        self.assertNotIn("simulated outage",result.model_dump_json())

    def test_failed_open_and_pre_case_audit(self):
        self.f.seed()
        before = trace.timeline(self.f.key,self.f.meta.run_id)
        result = self.read(expected_claim_id="CLM-009")
        self.assertIsNone(result.package)
        self.assertEqual(trace.timeline(self.f.key,self.f.meta.run_id),before)
        self.assertEqual(json.loads((self.f.root/f"t05-{result.attempt_id}-end.json").read_text())["status"],"rejected")
        with patch.object(audit,"append",side_effect=trace.TraceFailure):
            self.assertIsNone(self.read().package)
