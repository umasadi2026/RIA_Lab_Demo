"""D.3A observations are in-memory only, in synthetic disposable case stores."""
import inspect
import json
import sqlite3
import subprocess
import unittest
from contextlib import closing
from dataclasses import FrozenInstanceError, replace
from hashlib import sha256
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from backend import investigations as states, traceability as trace
from backend.agents import a05
from backend.contracts.a05 import A05Result, A05Task
from backend.tools import evidence_package as t05
from backend.tools.documents import _reader
from backend.tools.rules import Exposure
from tests.integration import test_case_evidence as fixtures
from tests.unit import test_a05 as baseline


def snapshot():
    with states._transaction() as db:
        tables = sorted(row[0] for row in db.execute("SELECT name FROM sqlite_schema WHERE type='table'"))
        return tables, {name: list(db.execute(f"SELECT * FROM {name}")) for name in tables
                        if name.startswith(("review_", "document_", "feedback_", "a05_"))
                        or name in ("investigations", "snapshots")}


class Retention(unittest.TestCase):
    def seed(self, n=1, **options):
        case = baseline.Assessment()
        self.addCleanup(case.doCleanups)
        case.seed(n, **options)
        self.case, self.task, self.parent = case, case.task, case.f.parent

    def execute(self, *, public=False, change=None):
        # Record the actual release before A05 revalidates it, and independently
        # observe the object consumed by the existing decision function.
        before = snapshot()
        captures, decisions, forbidden = [], [], []
        assess, original = a05._assess, Path.open

        def observe(*args, **kwargs):
            raw = t05.assemble_evidence_package(*args, **kwargs)
            captures.append((raw, raw.package.model_dump_json().encode() if raw.package else None))
            return change(raw) if change else raw

        def decision(*args):
            result = assess(*args)
            decisions.append((args[-1].package, result, result.model_dump_json()))
            return result

        def guard(path, *args, **kwargs):
            if "supplemental" in path.parts:
                forbidden.append(path)
                raise AssertionError("supplemental read")
            return original(path, *args, **kwargs)

        entry = a05.assess_recovery if public else a05._assess_with_evidence
        with patch.object(a05, "assemble_evidence_package", side_effect=observe) as tool, \
                patch.object(a05, "_assess", side_effect=decision), patch.object(Path, "open", guard):
            value = entry(self.task, parent=self.parent)
        expected_request = t05.CaseRequest(
            investigation_id=self.task.investigation_id, expected_claim_id=self.task.claim_id,
            expected_state_version=self.task.investigation_version,
            evidence_version=self.task.evidence_version)
        tool.assert_called_once_with(expected_request, parent=self.parent)
        self.assertFalse(forbidden)
        self.assertEqual(before, snapshot())
        events = trace.timeline(self.task.investigation_id, self.parent.run_id)
        self.assertTrue(all(e.kind == "tool" for e in events
                            if e.parent_invocation_id == self.task.invocation_id))
        r = value if public else value.result
        self.assertIs(type(r), A05Result)
        self.assertTrue(r.human_approval_required and r.simulation_only)
        self.assertFalse(r.execution_authorized)
        if r.disposition != "supported":
            self.case.stopped(r, r.disposition)
        if r.disposition in ("technical_failure", "invalid_or_stale"):
            if not public:
                self.assertIsNone(value.package)
            return value
        self.assertIsNone(change)
        (raw, expected), = captures
        (consumed, result, serialized), = decisions
        self.assertIs(r, result)
        self.assertEqual(r.model_dump_json(), serialized)
        self.assertEqual((r.assembly_attempt_id, r.events, r.assembly_status, r.reason),
                         (raw.attempt_id, raw.events, raw.status, raw.reason))
        if not public:
            self.assertIs(value.package, consumed)
            self.assertEqual(value.package, raw.package)
            if expected is not None:
                actual = value.package.model_dump_json().encode()
                self.assertEqual(sha256(actual).digest(), sha256(expected).digest())
                self.assertEqual(json.loads(actual), json.loads(expected))
                self.assertEqual(actual, expected)
                self.assertNotIn(b"MEM-", actual)
                self.assertNotIn(b"EXP-", actual)
                self.assertEqual(value.package.governance.limitations, r.limitations)
        return value

    def parity(self, disposition):
        pair = self.execute()
        r = pair.result
        self.assertEqual(r.disposition, disposition)
        public = self.execute(public=True)
        self.assertNotEqual(public.result_id, r.result_id)
        self.assertNotEqual(public.assembly_attempt_id, r.assembly_attempt_id)
        self.assertEqual([(e.tool, e.outcome) for e in public.events],
                         [(e.tool, e.outcome) for e in r.events])
        volatile = {"result_id", "assembly_attempt_id", "events"}
        self.assertEqual(public.model_dump(exclude=volatile), r.model_dump(exclude=volatile))
        return pair

    def test_signature_and_invalid_inputs(self):
        sig = inspect.signature(a05.assess_recovery)
        self.assertEqual(tuple(sig.parameters), ("task", "parent"))
        self.assertIs(sig.parameters["task"].kind, inspect.Parameter.POSITIONAL_OR_KEYWORD)
        self.assertIs(sig.parameters["parent"].kind, inspect.Parameter.KEYWORD_ONLY)
        self.assertTrue(all(p.default is inspect.Parameter.empty for p in sig.parameters.values()))
        self.assertEqual(a05.assess_recovery.__annotations__,
                         {"task": A05Task, "parent": trace.Record, "return": A05Result})
        self.seed()
        with patch.object(a05, "assemble_evidence_package") as tool:
            for entry in (a05.assess_recovery, a05._assess_with_evidence):
                for bad in ({}, self.task.model_copy(update={"package": None})):
                    with self.assertRaises(ValueError):
                        entry(bad, parent=self.parent)
                with self.assertRaises(ValueError):
                    entry(self.task, parent={})
                with self.assertRaises(TypeError):
                    entry(self.task, self.parent)
            tool.assert_not_called()

    def test_supported_against_original_sources(self):
        registry = json.loads(Path("data/registries/business_rules.json").read_bytes())
        page = subprocess.check_output([_reader(), "-f", "1", "-l", "1", "-enc", "UTF-8",
                                        "-eol", "unix", "-nopgbrk",
                                        "data/documents/DOC-005.pdf", "-"]).decode("utf-8")
        for n in (1, 3, 4):
            with self.subTest(n=n):
                self.seed(n)
                pair = self.parity("supported")
                p, r = pair.package, pair.result
                with self.assertRaises(FrozenInstanceError):
                    pair.package = None
                with closing(sqlite3.connect("file:data/sources/healthcare_sources.db?mode=ro&immutable=1",
                                             uri=True)) as db:
                    row, = db.execute("""SELECT c.claim_id,c.encounter_id,c.billed_amount_cents,
                        c.expected_payment_cents,r.paid_amount_cents,a.auth_record_id,a.authorization_id,
                        a.effective_start_date,a.effective_end_date FROM claims c
                        JOIN remittances r USING(claim_id,payer_id)
                        JOIN authorizations a USING(member_id,payer_id,procedure_code,facility_id)
                        WHERE c.claim_id=? AND c.authorization_reference IS NULL
                        AND c.service_date BETWEEN a.effective_start_date AND a.effective_end_date
                        AND a.authorization_status='APPROVED' AND r.adjudication_status='DENIED'
                        AND r.denial_category='AUTHORIZATION'""", (f"CLM-{n:03}",))
                record, = p.authorization.records
                encounter, = [x.source_id for x in p.claim.rows if x.table == "encounters"]
                f = p.financial
                self.assertEqual((p.claim.claim_id, encounter, f.billed_cents, f.expected_payment_cents,
                                  f.paid_amount_cents, record.source.source_id, record.authorization_id,
                                  record.effective_start.isoformat(), record.effective_end.isoformat()), row)
                self.assertEqual((r.correction.source, r.correction.proposed_value),
                                 (record.source, f"AUTH-460{n}"))
                self.assertEqual(record.authorization_id, r.correction.proposed_value)
                self.assertIsNone(p.authorization.submitted_reference)
                self.assertEqual((f.currency, f.reconciled_cents, r.potential_exposure_cents),
                                 ("USD", row[3] - row[4], row[3] - row[4]))
                self.assertEqual((p.governance.investigation_id, p.governance.state_version,
                                  p.governance.evidence_version),
                                 (r.investigation_id, r.investigation_version, r.evidence_version))
                self.assertEqual([dict(id=x.id, condition=x.condition, action=x.action, name=x.name)
                                  for x in p.policy.rules], registry["rules"])
                self.assertTrue(all(x.version == registry["version"] for x in p.policy.rules))
                ref = p.policy.original
                self.assertEqual((ref.source_id, ref.page_number, ref.source_version),
                                 (registry["policy_document_id"], 1, registry["version"]))
                self.assertEqual(ref.excerpt, page)
                for provision in (
                    "Fictional payer PAY-001", "Policy POL-001, version 1.0 | Effective 2026-10-01",
                    "PLAN-001, the synthetic outpatient MRI procedure MRI-BRAIN-WO requires prior "
                    "approval at the authorized facility",
                    "member, payer, plan, procedure, facility, authorization reference, approved "
                    "status and inclusive validity period",
                    "The date of service must fall within that validity period.",
                    "Review relevant patient correspondence even when structured approval exists.",
                    "If a submitted claim lacks its authorization reference and the provider can "
                    "establish applicable approval without unresolved conflict",
                    "original claim identifier, validated authorization reference and cited evidence",
                    "A reviewer must approve any mock correction.",
                    "No live claims may be submitted in this lab.",
                    "obtain payer or human clarification before recommending a correction.",
                    "Do not infer that the approval remains valid merely because it supports payment.",
                    "Authorization is not a guarantee of reimbursement.",
                    "The final payer decision and reconciliation determine collections.",
                    "For simulation and training only.",
                ):
                    self.assertIn(provision, ref.excerpt)
                self.assertEqual(r.policy_reference, ref)
                self.assertTrue(p.policy.checks and all(c.status == "valid" for c in p.policy.checks))

    def test_reviewed_context(self):
        self.seed(2, reviewed=True)
        pair = self.parity("clarification_required")
        self.assertEqual(pair.result.reason, "reviewed_context_only")
        statements = pair.package.authorization.persisted.review_binding.statements
        self.assertEqual(tuple(s.value for s in statements),
                         (fixtures.SUB, fixtures.PAY, fixtures.TRAIN, fixtures.WARN))
        self.assertIn(("DOC-001", 1), [(r.source_id, r.page_number) for r in pair.package.governance.sources])
        self.assertEqual(pair.package.policy.validation_status, "not_evaluated")

    def test_gaps_and_conflicts(self):
        for n in (2, 5, 6, 7, 8):
            self.seed(n)
            pair = self.parity("clarification_required")
            stage = pair.package.governance.stages[-1]
            if n == 8:
                self.assertTrue(stage.conflicts)
                self.assertEqual(pair.result.conflicts, stage.conflicts)
            else:
                self.assertTrue(stage.gaps)
                self.assertEqual(pair.result.gaps, stage.gaps)

    def test_paid(self):
        for n in (9, 10):
            self.seed(n, paid_history=True)
            self.assertEqual(self.parity("ineligible").package.financial.reconciled_cents, 0)

    def test_no_upstream_package(self):
        self.seed(stop=1)
        self.assertIsNone(self.parity("clarification_required").package)

    def test_missing_a03(self):
        self.seed(stop=2)
        pair = self.parity("clarification_required")
        self.assertEqual(pair.result.reason, "missing_a03")
        self.assertIsNone(pair.package.authorization.persisted)

    def test_unreconciled(self):
        self.seed()
        with patch.object(t05, "calculate_exposure", return_value=Exposure("ok", 79000)):
            pair = self.parity("clarification_required")
        f = pair.package.financial
        self.assertNotEqual(f.saved_exposure_cents, f.recalculated_cents)
        self.assertIsNone(f.reconciled_cents)
        self.assertIsNone(pair.result.potential_exposure_cents)

    def test_unsupported(self):
        self.seed()
        original = t05.validate_recovery_option

        def unsupported(*args):
            v = original(*args)
            return replace(v, status="unsupported", reason="Unsupported option",
                           sources=v.sources[:-1], validation=None)

        with patch.object(t05, "validate_recovery_option", unsupported):
            self.assertEqual(self.parity("unsupported").package.policy.validation_status, "unsupported")

    def test_early_exits(self):
        self.seed()
        with patch.object(a05, "assemble_evidence_package") as tool:
            for task, parent, reason in (
                    (self.task, self.parent.model_copy(update={"task_id": uuid4()}), "invalid_parent"),
                    (self.task, self.parent.model_copy(update={"attempt_id": uuid4()}), "unbound_parent"),
                    (self.task.model_copy(update={"investigation_version": 2}), self.parent, "stale_binding"),
                    (self.task.model_copy(update={"evidence_version": 8}), self.parent, "stale_binding")):
                pair = a05._assess_with_evidence(task, parent=parent)
                self.assertEqual(pair.result.reason, reason)
                self.case.stopped(pair.result, "invalid_or_stale")
                self.assertIsNone(pair.package)
            for error, disposition in ((states.NotFound, "invalid_or_stale"),
                                       (states.StorageError, "technical_failure")):
                with patch.object(a05, "_current", side_effect=error):
                    pair = a05._assess_with_evidence(self.task, parent=self.parent)
                    self.case.stopped(pair.result, disposition)
                    self.assertIsNone(pair.package)
            tool.assert_not_called()

    def test_stale_after_assembly_or_assessment(self):
        self.seed()
        state = self.case.f.state
        for reads in ([state, None], [state, state, None]):
            with patch.object(a05, "_current", side_effect=reads):
                self.assertEqual(self.execute().result.reason, "state_changed")
        with patch.object(a05, "_new_review", side_effect=[False, True]):
            self.assertEqual(self.execute().result.reason, "state_changed")

    def test_cross_claim_isolation(self):
        self.seed(3)
        earlier = self.execute()
        frozen = earlier.package.model_dump_json()
        self.seed(1)
        bad = self.execute(change=lambda r: r.model_copy(update={"package": earlier.package}))
        self.case.stopped(bad.result, "technical_failure")
        self.assertEqual(self.execute().result.correction.proposed_value, "AUTH-4601")
        self.assertEqual(earlier.package.model_dump_json(), frozen)

    def test_tampered_assembly(self):
        self.seed()
        for section, fields in (
                ("claim", dict(claim_id="CLM-004")),
                ("governance", dict(investigation_id=uuid4())),
                ("governance", dict(state_version=2)),
                ("governance", dict(evidence_version=8)),
                ("governance", dict(simulation_only=False)),
                ("financial", dict(expected_payment_cents=1)),
                ("authorization", dict(records=())),
                ("policy", dict(original=None)),
                ("policy", dict(rules=())),
                ("policy", dict(human_approval_required=False))):
            def corrupt(r):
                part = getattr(r.package, section).model_copy(update=fields)
                return r.model_copy(update={"package": r.package.model_copy(update={section: part})})

            with self.subTest(section=section, fields=fields):
                self.case.stopped(self.execute(change=corrupt).result, "technical_failure")

    def test_invalid_returns_and_provenance(self):
        self.seed()
        for change in (lambda r: None, lambda r: r.model_copy(update={"package": None}),
                       lambda r: r.model_copy(update={"attempt_id": uuid4()}),
                       lambda r: r.model_copy(update={"events": ()})):
            self.case.stopped(self.execute(change=change).result, "technical_failure")

    def test_source_rejection(self):
        self.seed(fault="patient")
        self.case.stopped(self.execute().result, "invalid_or_stale")

    def test_audit_failure(self):
        self.seed()
        with patch.object(t05.PackageAudit, "receipt", side_effect=trace.TraceFailure):
            self.assertEqual(self.execute().result.reason, "audit_or_storage_failure")

    def test_technical_failure(self):
        self.seed()
        with patch.object(t05, "get_payer_rules", side_effect=OSError("private detail")):
            pair = self.parity("technical_failure")
            self.assertNotIn("private detail", pair.result.model_dump_json())
