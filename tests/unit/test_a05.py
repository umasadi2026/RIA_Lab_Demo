"""Standalone A05 using synthetic upstream records, never upstream execution."""
import json
import sqlite3
import unittest
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from backend import investigations as db, traceability as trace
from backend.agents import a05
from backend.contracts.a05 import A05Task, A05Result
from backend.contracts import InvestigationState
from backend.tools.rules import Exposure
from backend.tools import evidence_package as t05
from tests.integration import test_case_evidence as fixtures


class Assessment(unittest.TestCase):
    def seed(self, n=1, *, paid_history=False, **options):
        f = self.f = fixtures.CaseReads()
        self.addCleanup(f.doCleanups)
        f.setUp()
        start = f.start

        def recorded(agent, kind="agent", *args, **kwargs):
            return start(agent, "agent" if agent == "A05" else kind, *args, **kwargs)

        with patch.object(f, "start", recorded):
            if paid_history:
                self.paid_history(f, f"CLM-{n:03}")
            else:
                f.seed(n, **options)
        self.task = A05Task(investigation_id=f.key, claim_id=f.state.claim_id,
                            investigation_version=f.state.investigation_version,
                            evidence_version=f.state.evidence_version, task_id=f.parent.task_id,
                            invocation_id=f.parent.invocation_id)

    def paid_history(self, f, key):
        # The C.2 fixture uses BR03 only for 009. Model the paid route from actual rows.
        with closing(sqlite3.connect("file:data/sources/healthcare_sources.db?mode=ro&immutable=1",
                                     uri=True)) as conn:
            (patient, encounter, remittance, expected, paid, status), = conn.execute(
                """SELECT e.patient_id,c.encounter_id,r.remittance_id,c.expected_payment_cents,
                          r.paid_amount_cents,r.adjudication_status FROM claims c
                   JOIN remittances r USING(claim_id,payer_id) JOIN encounters e USING(encounter_id)
                   WHERE c.claim_id=?""", (key,))
        self.assertEqual((status, paid), ("PAID", expected))
        f.state = InvestigationState(claim_id=key, investigation_version=1, evidence_version=7,
                                     evidence_status="missing", status="pending")
        f.meta = db.create_investigation(f.state)
        f.key = f.state.investigation_id
        refs = tuple(fixtures.row(table, value) for table, value in (
            ("claims", key), ("patients", patient), ("encounters", encounter),
            ("remittances", remittance), (None, "BR03")))
        event = f.start("A02")
        for name, ref in zip(("get_claim", "get_patient", "get_encounter", "get_remittance"), refs):
            f.child(event, name, (ref,))
        f.child(event, "calculate_exposure")
        f.child(event, "get_payer_rules", refs[-1:])
        f.save(event, status="running", evidence_status="complete", evidence=refs,
               expected_payment_cents=expected, paid_amount_cents=paid, potential_exposure_cents=0)
        f.end(event, evidence=refs)
        f.parent = f.start("A05")

    def read(self, **changes):
        return a05.assess_recovery(self.task.model_copy(update=changes), parent=self.f.parent)

    def stopped(self, result, disposition):
        self.assertEqual(result.disposition, disposition, result.reason)
        self.assertIsNone(result.correction)
        self.assertIsNone(result.proposed_action)
        self.assertIsNone(result.recommendation_version)
        self.assertFalse(result.execution_authorized)
        if disposition in ("invalid_or_stale", "technical_failure"):
            self.assertFalse(result.evidence)
            self.assertIsNone(result.potential_exposure_cents)

    def positive(self, n):
        self.seed(n)
        key = f"CLM-{n:03}"
        with closing(sqlite3.connect("file:data/sources/healthcare_sources.db?mode=ro&immutable=1",
                                     uri=True)) as conn:
            conn.row_factory = sqlite3.Row
            row, = conn.execute("""SELECT c.*, e.patient_id,r.remittance_id,r.paid_amount_cents,
                r.adjudication_status,r.denial_category,a.auth_record_id,a.authorization_id
                FROM claims c JOIN encounters e USING(encounter_id)
                JOIN remittances r USING(claim_id,payer_id)
                JOIN authorizations a USING(member_id,payer_id)
                WHERE c.claim_id=? AND a.procedure_code=c.procedure_code AND a.facility_id=c.facility_id
                AND c.service_date BETWEEN a.effective_start_date AND a.effective_end_date
                AND a.authorization_status='APPROVED'""", (key,))
        self.assertEqual((row["adjudication_status"], row["denial_category"]), ("DENIED", "AUTHORIZATION"))
        self.assertIsNone(row["authorization_reference"])
        previous = db.get_history(self.f.key)
        with patch.object(a05, "assemble_evidence_package", wraps=t05.assemble_evidence_package) as tool:
            result = self.read()
            tool.assert_called_once_with(self.f.request, parent=self.f.parent)
        self.assertEqual(result.disposition, "supported", result.reason)
        self.assertEqual(A05Result.model_validate_json(result.model_dump_json()), result)
        self.assertEqual(result.claim_id, key)
        self.assertEqual(result.correction.claim_id, key)
        self.assertEqual(result.proposed_action, "mock_corrected_claim")
        self.assertEqual(result.correction.field, "claims.authorization_reference")
        self.assertIsNone(result.correction.original_value)
        self.assertEqual(result.correction.proposed_value, row["authorization_id"])
        self.assertEqual(result.correction.source.source_id, row["auth_record_id"])
        self.assertIn(row["authorization_id"], result.summary)
        self.assertEqual((result.billed_cents, result.expected_payment_cents, result.paid_amount_cents),
                         (row["billed_amount_cents"], row["expected_payment_cents"], row["paid_amount_cents"]))
        self.assertEqual(result.potential_exposure_cents, row["expected_payment_cents"] - row["paid_amount_cents"])
        self.assertEqual({r.source_id for r in result.evidence if r.kind == "row"},
                         {key, row["patient_id"], row["encounter_id"], row["remittance_id"], row["auth_record_id"]})
        registry = json.loads(Path("data/registries/business_rules.json").read_bytes())
        self.assertEqual({r.source_id for r in result.evidence if r.kind == "rule"},
                         {r["id"] for r in registry["rules"]})
        self.assertEqual((result.policy_id, result.policy_reference.source_id, result.policy_reference.page_number),
                         (registry["policy_id"], registry["policy_document_id"], 1))
        self.assertIn("A reviewer must approve any mock correction.", result.policy_reference.excerpt)
        self.assertEqual(result.review_requirement, "recovery_approval")
        self.assertTrue(result.human_approval_required and result.simulation_only)
        self.assertFalse(result.execution_authorized)
        self.assertEqual(db.get_history(self.f.key), previous)
        self.assertEqual(len(result.events), 9)
        self.assertNotIn("MEM-", result.model_dump_json())
        self.assertNotIn("EXP-", result.model_dump_json())
        self.assertEqual({e.kind for e in trace.timeline(self.f.key, self.f.meta.run_id)
                          if e.parent_invocation_id == self.task.invocation_id}, {"tool"})

    def test_structured_001(self):
        self.positive(1)

    def test_structured_003(self):
        self.positive(3)

    def test_structured_004(self):
        self.positive(4)

    def test_restricted_002(self):
        self.seed(2, reviewed=True)
        r = self.read()
        self.stopped(r, "clarification_required")
        self.assertEqual(r.reason, "reviewed_context_only")
        self.assertTrue(any(e.source_id == "DOC-001" and e.page_number == 1 for e in r.evidence))

    def pending(self, n, document):
        self.seed(n)
        r = self.read()
        self.stopped(r, "clarification_required")
        self.assertTrue(r.gaps)
        self.assertIn(document, [e.source_id for e in r.evidence])

    def test_pending_002(self):
        self.pending(2, "DOC-001")

    def test_incomplete_005(self):
        self.pending(5, "DOC-002")

    def test_unresolved_006(self):
        self.pending(6, "DOC-003")

    def test_unresolved_007(self):
        self.pending(7, "DOC-004")

    def test_conflict_008(self):
        self.seed(8)
        r = self.read()
        self.stopped(r, "clarification_required")
        self.assertTrue(r.conflicts)
        self.assertEqual({e.source_id for e in r.evidence if e.table == "authorizations"}, {"AR-005","AR-006"})

    def paid(self, n):
        self.seed(n, paid_history=True)
        r = self.read()
        self.stopped(r, "ineligible")
        self.assertEqual(r.potential_exposure_cents, 0)
        self.assertEqual(r.reason, "wrong_route")

    def test_paid_009(self):
        self.paid(9)

    def test_paid_010(self):
        self.paid(10)

    def test_mismatched_paid_history(self):
        self.seed(10, stop=2)
        r = self.read()
        self.stopped(r, "invalid_or_stale")
        self.assertEqual(r.reason, "source_mismatch")

    def test_missing_upstream(self):
        self.seed(stop=1)
        self.stopped(self.read(), "clarification_required")

    def test_missing_assessment(self):
        self.seed(stop=2)
        r = self.read()
        self.stopped(r, "clarification_required")
        self.assertEqual(r.reason, "missing_a03")

    def test_unreconciled(self):
        self.seed()
        for exposure in (Exposure("ok", 79000), Exposure("missing_input")):
            with patch.object(t05, "calculate_exposure", return_value=exposure):
                r = self.read()
                self.stopped(r, "clarification_required")
                self.assertIsNone(r.potential_exposure_cents)

    def test_binding(self):
        self.seed()
        with patch.object(a05, "assemble_evidence_package") as tool:
            for key, value in (("investigation_id", uuid4()), ("task_id", uuid4()),
                               ("claim_id", "CLM-003"), ("investigation_version", 2),
                               ("evidence_version", 8), ("parent_invocation_id", uuid4()),
                               ("invocation_id", uuid4())):
                self.stopped(self.read(**{key: value}), "invalid_or_stale")
            for key in ("attempt_id", "run_id"):
                parent = self.f.parent.model_copy(update={key: uuid4()})
                self.stopped(a05.assess_recovery(self.task, parent=parent), "invalid_or_stale")
            tool.assert_not_called()

    def test_untrusted_inputs(self):
        self.seed()
        with patch.object(a05, "assemble_evidence_package") as tool:
            for field in ("notes", "experiment_id", "action", "authorization_id", "package", "eligible"):
                with self.assertRaises(ValueError):
                    self.read(**{field: "untrusted"})
            with self.assertRaises(ValueError):
                a05.assess_recovery({}, parent=self.f.parent)
            tool.assert_not_called()

    def test_unsupported(self):
        self.seed()
        original = t05.validate_recovery_option

        def deny(*args):
            value = original(*args)
            return replace(value, status="unsupported", reason="Unsupported option",
                           sources=value.sources[:-1], validation=None)

        with patch.object(t05, "validate_recovery_option", deny):
            self.stopped(self.read(), "unsupported")

    def test_source_mismatch(self):
        self.seed(fault="patient")
        self.stopped(self.read(), "invalid_or_stale")

    def test_technical(self):
        self.seed()
        with patch.object(t05, "get_payer_rules", side_effect=OSError("private failure")):
            r = self.read()
            self.stopped(r, "technical_failure")
            self.assertEqual(r.assembly_status, "technical_failure")
            self.assertNotIn("private failure", r.model_dump_json())

    def test_audit_outage(self):
        self.seed()
        with patch.object(t05.PackageAudit, "receipt", side_effect=trace.TraceFailure):
            self.stopped(self.read(), "technical_failure")

    def test_repeatability(self):
        self.seed()
        a, b = self.read(), self.read()
        self.assertEqual(a.disposition, "supported")
        self.assertNotEqual(a.assembly_attempt_id, b.assembly_attempt_id)
        volatile = {"result_id", "assembly_attempt_id", "events"}
        self.assertEqual(a.model_dump(exclude=volatile), b.model_dump(exclude=volatile))

    def alter(self, change):
        def amended(*args, **kw):
            real = t05.assemble_evidence_package(*args, **kw)
            return change(real)

        with patch.object(a05, "assemble_evidence_package", amended):
            return self.read()

    def test_replayed_package(self):
        self.seed()
        r = t05.assemble_evidence_package(self.f.request, parent=self.f.parent)
        self.assertEqual(r.status, "complete")
        with patch.object(a05, "assemble_evidence_package", return_value=r):
            self.stopped(self.read(), "technical_failure")

    def test_missing_or_invalid_links(self):
        self.seed()
        for mutation in (lambda r: r.model_copy(update={"events": ()}),
                         lambda r: r.model_copy(update={"attempt_id": uuid4()}),
                         lambda r: r.model_copy(update={"events": r.events[:-1] + (
                             r.events[-1].model_copy(update={"terminal": uuid4()}),)})):
            self.stopped(self.alter(mutation), "technical_failure")

    def test_inconsistent_package(self):
        self.seed()
        for field, changes in (
                ("claim", dict(claim_id="CLM-004")),
                ("governance", dict(investigation_id=uuid4())),
                ("governance", dict(evidence_version=8)),
                ("governance", dict(run_id=uuid4())),
                ("governance", dict(sources=())),
                ("financial", dict(expected_payment_cents=50000)),
                ("financial", dict(calculation_event_id=uuid4())),
                ("financial", dict(recalculated_cents=75000)),
                ("authorization", dict(submitted_reference="AUTH-4601")),
                ("authorization", dict(records=())),
                ("policy", dict(human_approval_required=False)),
                ("policy", dict(policy_id="POL-002")),
                ("policy", dict(original=None)),
                ("policy", dict(rules=())),
                ("policy", dict(validation_status="unsupported")),
                ("policy", dict(evaluated_option="appeal")),
                ("policy", dict(checks=()))):
            def change(r):
                part = getattr(r.package, field).model_copy(update=changes)
                return r.model_copy(update={"package": r.package.model_copy(update={field: part})})

            with self.subTest(field=field, changes=changes):
                self.stopped(self.alter(change), "technical_failure")

    def test_contaminated_evidence(self):
        self.seed()
        for path, wrong in (
                (("authorization", "records", 0, "authorization_id"), "AUTH-4603"),
                (("authorization", "records", 0, "authorization_id"), ""),
                (("authorization", "persisted", "applicable_id"), None),
                (("authorization", "persisted", "applicable_id"), "AUTH-4604"),
                (("claim", "rows", 0, "source_id"), "CLM-003"),
                (("policy", "original", "page_number"), 2),
                (("policy", "original", "source_id"), "DOC-002"),
                (("policy", "references", 0), "claims/CLM-004"),
                (("policy", "checks", 0, "status"), "invalid")):
            def change(r):
                data = r.model_dump(mode="json")
                target = data["package"]
                for key in path[:-1]:
                    target = target[key]
                target[path[-1]] = wrong
                return t05.AssemblyResult.model_validate_json(json.dumps(data))

            with self.subTest(path=path):
                self.stopped(self.alter(change), "technical_failure")

    def test_concurrent_change(self):
        self.seed()

        def change(r):
            db.save_state(self.f.key, self.f.state.model_copy(update={"investigation_version": 4}),
                          expected_version=3)
            return r

        self.stopped(self.alter(change), "invalid_or_stale")

    def test_review_after_read(self):
        self.seed()

        def intervene(result):
            with db._transaction(write=True) as store:
                store.execute("INSERT INTO review_requests(request_id,investigation_id,version,review_type,payload) "
                              "VALUES (?,?,?,?,?)", (str(uuid4()), str(self.f.key), 3,
                                                     "evidence_clarification", "{}"))
            return result

        self.stopped(self.alter(intervene), "invalid_or_stale")

    def test_changed_policy_excerpt(self):
        self.seed()

        def change(result):
            page = result.package.policy.original.model_copy(update={"excerpt": "Unverified"})
            policy = result.package.policy.model_copy(update={"original": page})
            package = result.package.model_copy(update={"policy": policy})
            return result.model_copy(update={"package": package})

        self.stopped(self.alter(change), "technical_failure")

    def test_foreign_rule(self):
        self.seed()

        def change(result):
            old = result.package.policy
            rules = old.rules[:-1] + (replace(old.rules[-1], id="BR98"),)
            package = result.package.model_copy(update={"policy": old.model_copy(update={"rules": rules})})
            return result.model_copy(update={"package": package})

        self.stopped(self.alter(change), "technical_failure")

    def test_no_supplemental_access(self):
        self.seed()
        original = Path.open

        def inspect(path, *args, **kwargs):
            if "supplemental" in path.parts:
                self.fail("Supplemental access")
            return original(path, *args, **kwargs)

        with patch.object(Path, "open", inspect):
            self.assertEqual(self.read().disposition, "supported")

    def test_closed_parent(self):
        self.seed()
        self.f.end(self.f.parent)
        with patch.object(a05, "assemble_evidence_package") as tool:
            self.stopped(self.read(), "invalid_or_stale")
            tool.assert_not_called()
