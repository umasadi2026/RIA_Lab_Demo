"""Transport tests. IDs and links below are synthetic contract data only."""
import unittest
from uuid import uuid4

from pydantic import ValidationError
from backend.contracts.a05 import A05Task, A05Result


class Contracts(unittest.TestCase):
    def setUp(self):
        self.task = dict(investigation_id=uuid4(), task_id=uuid4(), invocation_id=uuid4(),
                         claim_id="CLM-001", investigation_version=3, evidence_version=9)
        rows = tuple(dict(kind="row", table=t, source_id=k, source_version="1.0") for t, k in (
            ("claims", "CLM-001"), ("patients", "PAT-001"), ("encounters", "ENC-1001"),
            ("remittances", "REM-001"), ("authorizations", "AR-001")))
        rules = tuple(dict(kind="rule", source_id=f"BR{i:02}", source_version="1.0") for i in range(1, 10))
        page = dict(kind="page", source_id="DOC-005", source_version="1.0", page_number=1,
                    excerpt="A reviewer must approve any mock correction.")
        links = tuple(dict(tool=t, outcome=o, start=uuid4(), terminal=uuid4(),
                           invocation_id=uuid4(), attempt_id=uuid4()) for t, o in (
            ("get_case_evidence", "complete"), ("get_claim", "ok"), ("get_authorization", "ok"),
            ("get_payer_rules", "ok"), ("calculate_exposure", "ok"),
            ("validate_recovery_option", "supported"), ("extract_pdf_text", "ok"),
            ("get_case_evidence", "complete"), ("assemble_evidence_package", "complete")))
        self.data = dict(**self.task, run_id=uuid4(), attempt_id=uuid4(), result_id=uuid4(),
                         status="succeeded", disposition="supported", reason="verified",
                         summary="Mock correction requires approval.", evidence_status="complete",
                         evidence=rows + rules + (page,), policy_id="POL-001", policy_reference=page,
                         assembly_status="complete", assembly_attempt_id=uuid4(), events=links,
                         calculation_event_id=uuid4(), expected_payment_cents=80000, paid_amount_cents=0,
                         potential_exposure_cents=80000, review_requirement="recovery_approval",
                         human_approval_required=True, simulation_only=True, execution_authorized=False,
                         proposed_action="mock_corrected_claim", recommendation_version=1,
                         correction=dict(claim_id="CLM-001", field="claims.authorization_reference",
                                         original_value=None, proposed_value="AUTH-4601", source=rows[-1]))

    def reject(self, **change):
        with self.assertRaises(ValidationError):
            A05Result(**(self.data | change))

    def test_round_trip(self):
        for cls, fields in ((A05Task, self.task), (A05Result, self.data)):
            obj = cls(**fields)
            self.assertEqual(cls.model_validate_json(obj.model_dump_json()), obj)

    def test_required(self):
        for cls, fields in ((A05Task, self.task), (A05Result, self.data)):
            for key in fields:
                with self.subTest(key=key), self.assertRaises(ValidationError):
                    cls(**{k: v for k, v in fields.items() if k != key})

    def test_task_binding(self):
        for key, value in (("investigation_version", 0), ("evidence_version", True),
                           ("invocation_id", "abc"), ("claim_id", "001"),
                           ("parent_invocation_id", self.task["invocation_id"]),
                           ("task_id", self.task["invocation_id"]), ("agent_id", "A03")):
            with self.assertRaises(ValidationError):
                A05Task(**(self.task | {key: value}))

    def test_no_caller_facts(self):
        for name in ("expected_payment_cents", "eligible", "authorization_id", "approved",
                     "action", "experiment_id", "notes", "prompt", "package", "objective"):
            with self.assertRaises(ValidationError):
                A05Task(**self.task, **{name: "untrusted"})
        for name in ("potential_recovery", "notes", "experiment_id", "approval", "ai"):
            self.reject(**{name: "untrusted"})

    def test_precision(self):
        for key in ("expected_payment_cents", "paid_amount_cents", "potential_exposure_cents"):
            for value in (None, -1, False, 80000.0, "80000", 7):
                self.reject(**{key: value})
        self.reject(currency="EUR")

    def test_unknown(self):
        result = A05Result(**self.task, run_id=uuid4(), attempt_id=uuid4(), result_id=uuid4(),
                           status="blocked", disposition="invalid_or_stale", reason="stale_state",
                           summary="Reload.", evidence_status="missing", assembly_status=None,
                           assembly_attempt_id=None, review_requirement="reload",
                           human_approval_required=True, simulation_only=True, execution_authorized=False)
        self.assertIsNone(result.potential_exposure_cents)
        self.assertIsNone(result.correction)

    def test_governance(self):
        for key, value in (("human_approval_required", False), ("human_approval_required", 1),
                           ("review_requirement", "none"), ("proposed_action", "appeal"),
                           ("execution_authorized", True), ("simulation_only", False),
                           ("assembly_status", "blocked"), ("recommendation_version", 2)):
            self.reject(**{key: value})

    def test_no_blocked_proposal(self):
        for outcome, review in (("unsupported", "none"), ("clarification_required", "evidence_clarification"),
                                ("ineligible", "route_review")):
            self.reject(status="blocked", disposition=outcome, assembly_status="blocked",
                        review_requirement=review)
        self.reject(status="failed")
        self.reject(disposition="invalid_or_stale")

    def test_correction(self):
        for key, value in (("field", "paid"), ("original_value", ""), ("proposed_value", None),
                           ("proposed_value", "AR-001"), ("claim_id", "CLM-003"),
                           ("source", self.data["evidence"][0])):
            self.reject(correction=self.data["correction"] | {key: value})

    def test_references(self):
        for i in range(len(self.data["evidence"])):
            refs = self.data["evidence"]
            self.reject(evidence=refs[:i]+refs[i+1:])
        self.reject(policy_reference=self.data["policy_reference"] | dict(page_number=2))
        self.reject(events=self.data["events"][1:])
        self.reject(conflicts=("Contradiction",))
