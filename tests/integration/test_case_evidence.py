"""Disposable T04 stores. All upstream events, assessments and reviews are synthetic fixtures."""
import json
import sqlite3
import unittest
from dataclasses import replace
from contextlib import closing
from datetime import UTC, date, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

from backend import investigations as states, reviews, document_reviews as documents, traceability as trace
from backend.agents import a03_runtime, a04_runtime
from backend.agents.a04_model import Attempt, Reply, Request, VERSION
from backend.contracts import EvidenceReference, InvestigationState
from backend.contracts.a03 import A03Result, AuthorizationCandidate, ReviewBinding, ReviewedStatement
from backend.contracts.a04 import (A04Task, A04Result, DocumentDecision, DocumentCoverage,
                                   DocumentReviewDecision, DocumentReviewRequest, Passage)
from backend.tools import case_evidence as tool
from backend.traceability import tools as audit
from tests.unit.test_a03_binding import SUB, PAY, TRAIN, WARN
from tests.unit.test_a04_grounding import candidate


def row(table, key):
    return EvidenceReference(kind="row" if table else "rule", table=table,
                             source_id=key, source_version="1.0")


class CaseReads(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(patch.object(states, "_RUNTIME", self.root))
        for init in (states.initialize, trace.initialize, reviews.initialize,
                     a03_runtime.initialize, a04_runtime.initialize):
            init()

    def start(self, agent, kind="agent", parent=None, **extra):
        event = trace.Record(investigation_id=self.key, run_id=self.meta.run_id,
                             task_id=parent.task_id if kind in ("tool", "model") else uuid4(),
                             invocation_id=extra.pop("invocation_id", uuid4()),
                             attempt_id=extra.pop("attempt_id", uuid4()),
                             parent_invocation_id=parent.invocation_id if parent else None,
                             parent_task_id=parent.task_id if parent else None,
                             agent_id=agent, kind=kind, timestamp=datetime.now(UTC),
                             status="running", **extra)
        trace.append(event)
        return event

    def end(self, event, **fields):
        trace.append(event.model_copy(update=dict(event_id=uuid4(), timestamp=datetime.now(UTC),
                                                 status="succeeded", duration_ms=1, **fields)))

    def child(self, parent, name, refs=(), outcome="ok"):
        e = self.start(parent.agent_id, "tool", parent, tool_name=name)
        self.end(e, outcome=outcome, evidence=refs)

    def save(self, event, **fields):
        old = self.state
        self.state = states.save_state(self.key, old.model_copy(update=dict(
            investigation_version=old.investigation_version + 1,
            evidence_version=old.evidence_version + 1,
            task_ids=old.task_ids + (event.task_id,), **fields)),
            expected_version=old.investigation_version)

    def seed(self, n=1, *, stop=3, fault=None, reviewed=False):
        claim = f"CLM-{n:03}"
        self.state = InvestigationState(claim_id=claim, investigation_version=1,
                                        evidence_version=7, evidence_status="missing", status="pending")
        self.meta = states.create_investigation(self.state)
        self.key = self.state.investigation_id
        if stop > 1:
            # Independent source joins, no calls to assessment code.
            with closing(sqlite3.connect("file:data/sources/healthcare_sources.db?mode=ro&immutable=1",
                                         uri=True)) as db:
                db.row_factory = sqlite3.Row
                c, = db.execute("""SELECT c.*, e.patient_id, r.remittance_id, r.paid_amount_cents
                    FROM claims c JOIN encounters e USING(encounter_id)
                    JOIN remittances r USING(claim_id,payer_id) WHERE claim_id=?""", (claim,))
                self.auth = list(db.execute("SELECT * FROM authorizations WHERE member_id=? AND payer_id=?",
                                            (c["member_id"], c["payer_id"])))
                self.docs = tuple(row("document_index", r[0]) for r in db.execute(
                    "SELECT document_id FROM document_index WHERE member_id=? AND payer_id=?",
                    (c["member_id"], c["payer_id"])))
            self.context = (row("claims", claim), row("patients", c["patient_id"]),
                            row("encounters", c["encounter_id"]))
            refs = self.context + (row("remittances", c["remittance_id"]),)
            refs += (row(None, "BR03"),) if n == 9 else (row(None, "BR01"), row(None, "BR02"))
            if fault == "patient":
                refs = (refs[0], row("patients", "PAT-009")) + refs[2:]
            if fault == "missing_ref":
                refs = refs[:-1]
            self.a02 = self.start("A02")
            for name, ref in zip(("get_claim", "get_patient", "get_encounter", "get_remittance"), refs):
                self.child(self.a02, name, (ref,))
            self.child(self.a02, "calculate_exposure")
            if n != 9:
                self.child(self.a02, "get_payer_rules", (refs[4],))
                self.child(self.a02, "get_denial_definition", (refs[4],))
            self.child(self.a02, "get_payer_rules", refs[-1:])
            expected, paid = c["expected_payment_cents"], c["paid_amount_cents"]
            self.save(self.a02, status="running", evidence_status="complete", evidence=refs,
                      expected_payment_cents=expected, paid_amount_cents=paid + int(fault == "amount"),
                      potential_exposure_cents=max(0, expected-paid))
            if fault != "terminal":
                self.end(self.a02, evidence=refs)
            if stop == 3:
                self.assess(self.a02, fault=fault)
                if reviewed:
                    self.review()
        self.parent = self.start("A05", "runtime")
        self.request = tool.CaseRequest(investigation_id=self.key, expected_claim_id=claim,
                                        expected_state_version=self.state.investigation_version,
                                        evidence_version=self.state.evidence_version)

    def assess(self, parent, fault=None, binding=None):
        self.a03 = self.start("A03", parent=None if fault == "parent" else parent,
                               input_ref=str(binding.request_id) if binding else None)
        self.rid = uuid4()
        pending = () if binding else tuple(d.source_id for d in self.docs)
        conflict = len(self.auth) > 1
        outcome = "conflicting" if conflict else "incomplete" if pending else "valid"
        quality = "complete" if outcome == "valid" else outcome
        refs = self.context + self.docs + tuple(row(None, k) for k in ("BR04","BR05","BR06","BR08"))
        candidates = tuple(AuthorizationCandidate(
            source=row("authorizations", a["auth_record_id"]), authorization_id=a["authorization_id"],
            applicability="valid" if a["authorization_status"] == "APPROVED" else "invalid",
            findings=(a["authorization_status"],)) for a in self.auth)
        if binding:
            candidates += (AuthorizationCandidate(
                source=EvidenceReference(kind="page", source_id="DOC-001", source_version="1.0",
                                         page_number=1, excerpt="AUTH-4568"),
                authorization_id="AUTH-4568", applicability="valid", findings=("Approved",)),)
        refs += tuple(c.source for c in candidates)
        detail = A03Result(investigation_id=self.key, investigation_version=self.state.investigation_version,
                           claim_id=self.state.claim_id, invocation_id=self.a03.invocation_id,
                           parent_invocation_id=self.a03.parent_invocation_id, task_id=self.a03.task_id,
                           status="succeeded", evidence=refs, summary="Synthetic assessment",
                           evidence_status=quality, authorization_outcome=outcome,
                           sufficiency="sufficient" if outcome == "valid" else outcome,
                           correspondence_checked=True, candidates=candidates, pending_documents=pending,
                           suggested_next_step="A04" if pending else "human_clarification" if conflict else "A05",
                           gaps=("Review outstanding",) if pending else (),
                           conflicts=("APPROVED and CANCELLED",) if conflict else (), review_binding=binding)
        validation = self.start("A03", "tool", self.a03, tool_name="validate_authorization")
        for name, ref in zip(("get_claim","get_patient","get_encounter"), self.context):
            if name == "get_patient" and fault == "foreign_trace":
                ref = row("patients", "PAT-002")
            self.child(validation, name, (ref,))
        auth_refs = tuple(c.source for c in candidates if c.source.kind == "row")
        self.child(validation, "get_authorization", auth_refs, "ok" if auth_refs else "not_found")
        if fault != "child":
            self.child(validation, "find_documents", self.docs, "ok" if self.docs else "not_found")
        if binding:
            self.child(validation, "extract_pdf_text", (candidates[-1].source,))
        self.end(validation, outcome=outcome)
        self.child(self.a03, "get_payer_rules", tuple(r for r in refs if r.kind == "rule"))
        self.save(self.a03, status="running" if outcome == "valid" else "blocked",
                  evidence_status=quality, gaps=detail.gaps, conflicts=detail.conflicts,
                  evidence=tuple(dict.fromkeys(self.state.evidence + refs)))
        if fault != "detail":
            with states._transaction(write=True) as db:
                db.execute("INSERT INTO a03_results VALUES (?,?,?,?,?)",
                           (str(self.rid), str(self.key), self.state.investigation_version,
                            str(self.a03.invocation_id), detail.model_dump_json()))
        self.end(self.a03, evidence=refs, output_ref=str(self.rid), assessment=detail.sufficiency)

    def read(self, **overrides):
        return tool.get_case_evidence(self.request.model_copy(update=overrides), parent=self.parent)

    def review(self):
        """Handwritten offline custody fixture, never invoke an interpreter or an agent."""
        doc = "DOC-001"
        event = self.start("A04", parent=self.a03, input_ref=str(self.rid))
        task = A04Task(investigation_id=self.key, investigation_version=3, claim_id="CLM-002",
                       objective="Synthetic binding fixture", documents=self.docs,
                       invocation_id=event.invocation_id, task_id=event.task_id,
                       parent_invocation_id=self.a03.invocation_id)
        prepared = documents.prepare_documents(task)
        text = prepared.context()[0].pages[0].text
        lines = [line for line in text.splitlines() if line.strip()]
        fields = (("intent","member_id","plan_id","authorization_id","procedure_code",
                   "facility_id","effective_start_date","effective_end_date"),
                  ("payer_id",), ("issue_date",), ("conditions","limitations"),
                  ("limitations",), ("limitations",))
        passages = tuple(Passage(fields=f, page=EvidenceReference(
            kind="page", source_id=doc, source_version="1.0", page_number=1,
            origin="model_extracted", excerpt=lines[i])) for i,f in zip((6,1,3,7,8,9),fields))
        item = candidate(DocumentDecision(
            decision_id="synthetic", intent="approval", authorization_id="AUTH-4568",
            member_id="MEM-0002", payer_id="PAY-001", plan_id="PLAN-001", facility_id="FAC-001",
            procedure_code="MRI-BRAIN-WO", issue_date=date(2026,11,2),
            effective_start_date=date(2026,11,2), effective_end_date=date(2026,12,2),
            conditions=(SUB,), limitations=(PAY,TRAIN,WARN), passages=passages), key=doc)
        result = A04Result(task=task, investigation_id=self.key, task_id=event.task_id,
                           invocation_id=event.invocation_id, parent_invocation_id=self.a03.invocation_id,
                           status="succeeded", summary="Controlled fixture only", outcome="candidate",
                           evidence_status="incomplete", grounding="supported",
                           grounding_findings=("Fixture",), suggested_next_step="human_verification",
                           coverage=(DocumentCoverage(document_id=doc,page_count=1,pages=(1,)),),
                           interpretations=(item,), evidence=self.docs + tuple(p.page for p in passages))
        body = dict(model="fixture",prompt_version=VERSION,untrusted_document=dict(
            document_id=doc, source_version="1.0", pages=[dict(number=1,text=text)]))
        req = Request(uuid4(),event.invocation_id,doc,"fixture",(1,),json.dumps(body).encode())
        attempt = Attempt(req,uuid4(),1,Reply(item.model_dump_json()),None,None)
        self.child(event, "extract_pdf_text", (passages[0].page,))
        # Stored synthetic history in the disposable DB only.
        marker = self.start("A04","model",event,invocation_id=req.request_id,
                            attempt_id=attempt.attempt_id,model_name="fixture")
        self.end(marker,output_ref=str(attempt.attempt_id))
        self.save(event)
        run = a04_runtime.Execution(run_id=self.meta.run_id,upstream_id=self.rid,result=result,
                                    sources=documents._bindings(prepared),saved_version=4,attempts=(attempt,))
        with states._transaction(write=True) as db:
            a04_runtime._insert(db,run)
            db.execute("INSERT INTO a04_attempts(attempt_id,investigation_id,invocation_id,payload) VALUES (?,?,?,?)",
                       (str(attempt.attempt_id),str(self.key),str(event.invocation_id),
                        a04_runtime._ATTEMPT.dump_json(attempt).decode()))
        self.end(event,output_ref=str(result.result_id))
        request = DocumentReviewRequest(candidate=result,evidence_version=10)
        packet = documents.Packet(request=request,sources=run.sources)
        decision = DocumentReviewDecision(
            request=request,request_id=request.request_id,result_id=result.result_id,
            investigation_id=self.key,investigation_version=3,evidence_version=10,
            reviewer_id="synthetic",timestamp=datetime.now(UTC),rationale="Synthetic fixture only",
            decision="confirm",verification_status="verified",
            reviewed_pages=tuple(p.page.model_copy(update={"origin":"source"}) for p in passages))
        record = documents.Record(decision=decision,sources=run.sources,attestation=documents.Attestation(
            originals_inspected=True,accuracy_checked=True,completeness_checked=True,gaps=()))
        with states._transaction(write=True) as db:
            db.execute("INSERT INTO document_requests(request_id,result_id,investigation_id,version,payload) VALUES (?,?,?,?,?)",
                       (str(request.request_id),str(result.result_id),str(self.key),4,packet.model_dump_json()))
            db.execute("INSERT INTO document_decisions VALUES (?,?)",(str(request.request_id),record.model_dump_json()))
        effects = ("include_authorization_reference","payment_not_guaranteed","training_only","no_care_or_billing")
        statements = tuple(ReviewedStatement(document_id=doc,decision_id="synthetic",
                           field="limitations" if i else "conditions",item_index=max(0,i-1),
                           passage_indices=(max(3,i+2),),value=value,effect=effects[i])
                           for i,value in enumerate((SUB,PAY,TRAIN,WARN)))
        binding = ReviewBinding(request_id=request.request_id,result_id=result.result_id,
                                invocation_id=event.invocation_id,evidence_version=10,
                                mapping_revision="D28-v1",statements=statements)
        self.assess(event,binding=binding)

    def test_structured_001(self):
        self.seed()
        result = self.read()
        self.assertEqual(result.status,"complete",result)
        c = result.case
        self.assertEqual((c.claim_id,c.authorization.applicable_id,c.coverage),
                         ("CLM-001","AUTH-4601","no_indexed_correspondence"))
        self.assertEqual((c.expected_payment_cents,c.paid_amount_cents,c.potential_exposure_cents),
                         (80000,0,80000))
        self.assertEqual((c.frozen_source.adjudication_status,c.frozen_source.denial_category),
                         ("DENIED","AUTHORIZATION"))
        self.assertEqual(c.evidence,self.state.evidence)
        self.assertEqual([s.invocation_id for s in c.stages],[self.a02.invocation_id,self.a03.invocation_id])
        self.assertEqual(c.stages[-1].result_id,self.rid)

    def test_002_history_is_not_authority(self):
        self.seed(2)
        self.assertEqual(self.read().reason,"unresolved_review")

    def test_002_controlled_direct_successor(self):
        self.seed(2,reviewed=True)
        result = self.read()
        self.assertEqual(result.status,"complete",result)
        a = result.case.authorization
        self.assertEqual((a.applicable_id,a.candidates[0].source.page_number),("AUTH-4568",1))
        self.assertEqual(tuple(s.value for s in a.review_binding.statements),(SUB,PAY,TRAIN,WARN))
        self.assertEqual((a.review_binding.evidence_version,result.case.evidence_version),(10,11))
        self.assertTrue(result.case.stages[1].gaps)
        self.assertNotIn("AUTH-4568",trace.timeline(self.key,self.meta.run_id)[-1].model_dump_json())
        with states._transaction(write=True) as db:
            db.execute("INSERT INTO document_requests(request_id,result_id,investigation_id,version,payload) VALUES (?,?,?,?,?)",
                       (str(uuid4()),str(uuid4()),str(self.key),4,"{}"))
        stale = self.read()
        self.assertEqual(stale.status,"stale")
        self.assertIsNone(stale.case)

    def test_incomplete_005(self):
        self.seed(5)
        result = self.read()
        self.assertEqual(result.status,"blocked")
        self.assertEqual(result.case.authorization.pending_documents,("DOC-002",))
        self.assertTrue(result.case.stages[-1].gaps)

    def test_unresolved_007(self):
        self.seed(7)
        result = self.read()
        self.assertEqual(result.reason,"unresolved_review")
        self.assertEqual(result.case.authorization.pending_documents,("DOC-004",))
        self.assertIsNone(result.case.authorization.applicable_id)

    def test_conflict_008(self):
        self.seed(8)
        result = self.read()
        self.assertEqual(result.reason,"conflicting_evidence")
        self.assertTrue(result.case.stages[-1].conflicts)
        self.assertEqual({x.source.source_id for x in result.case.authorization.candidates},{"AR-005","AR-006"})
        self.assertIsNone(result.case.authorization.applicable_id)

    def test_paid_009(self):
        self.seed(9,stop=2)
        result = self.read()
        self.assertEqual(result.reason,"wrong_route")
        self.assertEqual(result.case.frozen_source.adjudication_status,"PAID")
        self.assertIsNone(result.case.authorization)

    def test_identity_and_version_pins(self):
        self.seed()
        for field, value, expected in [
            ("expected_claim_id","CLM-002","binding_mismatch"),
            ("investigation_id",uuid4(),"not_found"),
            ("expected_state_version",2,"stale"),("evidence_version",3,"stale"),
            ("a02_invocation_id",uuid4(),"binding_mismatch"),
            ("a03_invocation_id",uuid4(),"binding_mismatch"),
            ("a03_result_id",uuid4(),"binding_mismatch"),
            ("expected_state_version",True,"invalid_input"),
            ("expected_state_version",3.0,"invalid_input"),
            ("expected_state_version",0,"invalid_input"),
            ("investigation_id","bad","invalid_input")]:
            with self.subTest(field=field,value=value):
                result = self.read(**{field:value})
                self.assertEqual(result.status,expected)
                self.assertIsNone(result.case)
        self.assertEqual(self.read().status,"complete")

    def test_missing_a02(self):
        self.seed(stop=1)
        self.assertEqual(self.read().reason,"missing_a02")

    def test_missing_a03(self):
        self.seed(stop=2)
        result = self.read()
        self.assertEqual(result.reason,"missing_a03")
        self.assertIsNone(result.case.authorization)

    def test_independent_review_request(self):
        self.seed(5)
        with states._transaction(write=True) as db:
            db.execute("INSERT INTO review_requests(request_id,investigation_id,version,review_type,payload) VALUES (?,?,?,?,?)",
                       (str(uuid4()),str(self.key),3,"evidence_clarification","{}"))
        self.assertEqual(self.read().status,"stale")
        self.assertIsNone(self.read().case)

    def test_bad_lineage_and_sources(self):
        for fault in ("parent","terminal","detail","missing_ref","amount","patient","child","foreign_trace"):
            with self.subTest(fault=fault), TemporaryDirectory() as folder, patch.object(states,"_RUNTIME",Path(folder)):
                for init in (states.initialize,trace.initialize,reviews.initialize,a03_runtime.initialize):
                    init()
                self.seed(fault=fault)
                result = self.read()
                self.assertEqual(result.status,"binding_mismatch",result)
                self.assertIsNone(result.case)

    def test_read_only_and_repeatability(self):
        self.seed()
        def snapshot():
            with states._transaction() as db:
                return [s for s in db.iterdump() if "trace_events" not in s]
        before = snapshot()
        first = self.read()
        self.assertEqual(first.status,"complete")
        self.assertEqual(first,self.read())
        self.assertEqual(before,snapshot())
        self.assertEqual(list(self.root.glob("t04-*")),[])
        events = trace.timeline(self.key,self.meta.run_id,children_of=self.parent.invocation_id)
        self.assertEqual([e.status for e in events],["running","succeeded"]*2)
        self.assertEqual(events[0].attempt_id,events[1].attempt_id)
        self.assertEqual(events[1].evidence,first.case.evidence)
        self.assertIsNotNone(events[1].duration_ms)

    def test_store_failure(self):
        self.seed()
        with patch.object(states,"get_state",side_effect=states.StorageError):
            result = self.read()
        self.assertEqual(result.status,"technical_failure")
        self.assertIsNone(result.case)
        self.assertEqual(trace.timeline(self.key,self.meta.run_id)[-1].status,"failed")

    def test_missing_audit(self):
        self.seed()
        for target in (trace,audit):
            with self.subTest(target=target), patch.object(target,"append",side_effect=trace.TraceFailure):
                result = self.read()
                self.assertEqual(result.status,"technical_failure")
                self.assertIsNone(result.case)
        self.assertEqual(len(list(self.root.glob("t04-*"))),2)

    def test_pre_case_failure(self):
        self.seed()
        old = trace.timeline(self.key,self.meta.run_id)
        self.assertEqual(self.read(investigation_id=uuid4()).status,"not_found")
        file, = self.root.glob("t04-*.json")
        self.assertEqual(json.loads(file.read_text())["reason"],"unknown_investigation")
        self.assertNotIn("CLM",file.read_text())
        self.assertEqual(old,trace.timeline(self.key,self.meta.run_id))
        with patch.object(tool,"record_case_failure",side_effect=trace.TraceFailure):
            with self.assertRaises(trace.TraceFailure):
                self.read(investigation_id=uuid4())

    def test_supplemental_isolation(self):
        self.seed()
        reference = self.read()
        original = Path.open
        def guard(path,*args,**kwargs):
            self.assertNotIn("supplemental",path.parts)
            return original(path,*args,**kwargs)
        with patch.object(Path,"open",guard):
            for variant in range(1,6):
                self.assertEqual(self.read(),reference)
                self.assertEqual(self.read(experiment_id=f"EXP-{variant:02}").status,"invalid_input")

    def test_concurrent_change(self):
        self.seed()
        lookup = tool.get_claim
        def advance(key):
            states.save_state(self.key,self.state.model_copy(update={"investigation_version":4}),
                              expected_version=3)
            return lookup(key)
        with patch.object(tool,"get_claim",side_effect=advance):
            result = self.read()
        self.assertEqual(result.status,"stale")
        self.assertIsNone(result.case)

    def test_untrusted_review(self):
        self.seed(2,reviewed=True)
        for failure in (a04_runtime.ClarificationRequired,states.NotFound,trace.TraceFailure):
            with self.subTest(failure=failure), patch.object(a04_runtime,"get_review_binding",side_effect=failure):
                result = self.read()
                self.assertNotEqual(result.status,"complete")
                self.assertIsNone(result.case)

    def test_dropped_restriction(self):
        self.seed(2, reviewed=True)
        binding = a04_runtime.get_review_binding(self.key, version=5,
                    invocation_id=self.a03.invocation_id, result_id=self.rid)
        trimmed = binding.model_copy(update={"statements": binding.statements[:-1]})
        with patch.object(a04_runtime, "get_review_binding", return_value=trimmed):
            result = self.read()
        self.assertEqual(result.status, "stale")
        self.assertIsNone(result.case)

    def test_wrong_caller(self):
        self.seed()
        for change in (dict(run_id=uuid4()), dict(task_id=uuid4()), dict(agent_id="A02"),
                       dict(investigation_id=uuid4())):
            with self.subTest(change=change):
                parent = self.parent.model_copy(update=change)
                result = tool.get_case_evidence(self.request, parent=parent)
                self.assertEqual(result.status, "binding_mismatch")
                self.assertIsNone(result.case)

    def test_foreign_or_ambiguous_rows(self):
        self.seed()
        for name, args, changes in [
            ("get_patient", ("MEM-0001",), dict(payer_id="PAY-002")),
            ("get_encounter", ("ENC-1001",), dict(patient_id="PAT-002")),
            ("get_remittance", ("CLM-001",), dict(claim_id="CLM-009")),
            ("get_authorization", ("MEM-0001","PAY-001"), dict(member_id="MEM-0002")),
        ]:
            source = getattr(tool,name)(*args)
            match, = source.matches
            foreign = replace(match, record=replace(match.record, **changes))
            for matches in ((foreign,), (match, match), ()):
                with self.subTest(name=name, count=len(matches)), patch.object(
                        tool,name,return_value=replace(source,matches=matches)):
                    result = self.read()
                    self.assertEqual(result.status, "binding_mismatch")
                    self.assertIsNone(result.case)

    def test_inactive_and_advanced(self):
        self.seed()
        states.save_state(self.key,self.state.model_copy(update=dict(
            investigation_version=4,status="succeeded")),expected_version=3)
        result = self.read(expected_state_version=4)
        self.assertEqual(result.status,"stale")
        self.assertIsNone(result.case)

    def test_open_attempt(self):
        self.seed()
        self.start("A03")
        result = self.read()
        self.assertEqual(result.reason,"incomplete_trace")
        self.assertIsNone(result.case)

    def test_no_silent_fallback_after_document_conflict(self):
        self.seed(7)
        doc = self.start("A04", parent=self.a03, input_ref=str(self.rid))
        self.save(doc, evidence_status="conflicting", conflicts=("Unresolved correspondence conflict",))
        self.end(doc, output_ref=str(uuid4()))
        result = self.read(expected_state_version=4, evidence_version=10)
        self.assertEqual(result.reason, "unsupported_lineage")
        self.assertIsNone(result.case)
        self.assertEqual(states.get_state(self.key).conflicts, ("Unresolved correspondence conflict",))

    def test_pinned_direct_successor(self):
        self.seed()
        result = self.read(a02_invocation_id=self.a02.invocation_id,
                           a03_invocation_id=self.a03.invocation_id, a03_result_id=self.rid)
        self.assertEqual(result.status, "complete")
        self.assertEqual(result.case.stages[-1].input_version, 2)
        self.assertEqual(result.case.stages[-1].saved_version, 3)
        self.assertEqual(result.case.stages[-1].evidence_version, 9)

    def test_reader_exception_redacted(self):
        self.seed()
        with patch.object(tool, "get_claim", side_effect=RuntimeError("private fixture text")):
            result = self.read()
        events = trace.timeline(self.key,self.meta.run_id,children_of=self.parent.invocation_id)
        self.assertEqual(result.status,"technical_failure")
        self.assertIsNone(result.case)
        self.assertEqual([e.status for e in events],["running","failed"])
        self.assertEqual(events[0].attempt_id,events[1].attempt_id)
        self.assertNotIn("private fixture text",str(events))
