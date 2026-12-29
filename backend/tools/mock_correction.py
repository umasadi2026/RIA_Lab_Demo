"""D30 / BR09. A local simulated copy only, never a claim update or submission."""
from dataclasses import asdict, dataclass, replace
from uuid import UUID

from backend import investigations as states, reviews
from backend.agents import a01, a05_runtime as retained
from backend.orchestration import MissingTerminalTrace, digest, isolated, operation, projection, require
from backend.tools.claims import Claim, get_claim
from backend.tools.supervisor import ApprovalTarget


@dataclass(frozen=True)
class Simulation:
    request_id: UUID
    decision_id: UUID
    result_id: UUID
    target: str
    original: Claim
    simulated: Claim


def _inspect(db, iid, result_id, current):
    retained._schema(db)
    retained._pins()
    row = db.execute("SELECT * FROM a05_results WHERE result_id=? AND investigation_id=?",
                     (states._key(result_id), states._key(iid))).fetchone()
    require(row, "missing assessment")
    detail = retained._RetainedAssessment.model_validate_json(row[-2])
    require(row == retained._row(detail))
    r = detail.result
    meta = states._get(db, str(iid))
    # Check the required terminal before the retained reader indexes the event sequence.
    events = retained._events(db, meta)
    if not events or events[-1].event_id != detail.terminal_event_id:
        raise MissingTerminalTrace("missing or displaced A05 terminal trace")
    retained._inspect(db, detail, current)
    require(meta.active and meta.current_version == detail.saved_version
            and r.disposition == "supported" and r.policy_id == "POL-001"
            and r.correction and r.correction.claim_id == meta.claim_id
            and r.simulation_only and r.human_approval_required and not r.execution_authorized)
    require(not db.execute("SELECT 1 FROM document_requests WHERE investigation_id=?",
                           (str(iid),)).fetchone())
    state = states._snapshot(db, meta, meta.current_version)
    require(state.review_status == "approval_pending" and not state.decision_id)
    return state, detail, row[-1]


def _target(req, detail, checksum):
    return digest(dict(request=req.model_dump(mode="json"), assessment=checksum,
                       change=detail.result.correction.model_dump(mode="json")))


def request_correction(iid, version, result_id):
    """Capture a current, exact target and append its generic request in the same commit."""
    with operation(iid, version, "review") as (finish, _, ms):
        with states._transaction(write=True) as db:
            state, detail, checksum = _inspect(db, iid, result_id, True)
            r = detail.result
            case, binding = projection(state, r.run_id, r, ms)
            control = a01.decide(case, binding)
            require(control.next_action == "await_approval")
            req = reviews.ReviewRequest(investigation_id=iid, investigation_version=version,
                claim_id=r.claim_id, run_id=r.run_id, evidence_version=state.evidence_version,
                recommendation_version=r.recommendation_version, proposed_action=r.proposed_action,
                review_type="recovery_approval", rule_refs=reviews._rules("recovery_approval"),
                trace_event_id=detail.terminal_event_id)
            reviews._target(db, req)
            reviews._insert(db, """INSERT INTO review_requests
                (request_id,investigation_id,version,review_type,payload) VALUES (?,?,?,?,?)""",
                (str(req.request_id), str(iid), version, req.review_type, req.model_dump_json()))
            pin = _target(req, detail, checksum)
            finish(db, dict(request=str(req.request_id), result=str(result_id), target=pin,
                            supervisor=control.next_action, case_digest=binding.digest,
                            decision_digest=digest(control.model_dump(mode="json"))))
    return req, r.correction, pin


def record_review(decision, target, *, reviewer_role):
    """The operator confirms the displayed target. A generic approval alone is insufficient."""
    iid = decision.investigation_id
    require(reviewer_role == "analyst", "unauthorized reviewer role")
    with operation(iid, decision.investigation_version, "human") as (finish, ends, _):
        require("review" in ends, "no pinned review")
        _, pinned = ends["review"]
        require(decision.review_type == "recovery_approval" and decision.decision in ("approve", "reject")
                and pinned["request"] == str(decision.request_id) and target == pinned["target"])
        with states._transaction() as db:
            _, detail, checksum = _inspect(db, iid, UUID(pinned["result"]), False)
            req = reviews._request(db, decision.request_id)
            require(reviews._latest(db, req) and target == _target(req, detail, checksum))
        record = reviews.record_decision(decision, reviewer_role=reviewer_role)
        # The existing review store owns its commit. Interruption here leaves a blocking start.
        with states._transaction(write=True) as db:
            require(reviews._latest(db, record.request) and record.request == req)
            finish(db, dict(target=target, decision=str(decision.decision_id),
                            record=digest(record.model_dump(mode="json"))))
    return record


def prepare_mock_corrected_claim(iid, version, decision_id):
    """Recheck everything under one write lock. Release only after the audit commit."""
    isolated()
    with operation(iid, version, "mock") as (finish, ends, ms):
        require("review" in ends and "human" in ends, "missing bound decision")
        pinned, human = ends["review"][1], ends["human"][1]
        rid = UUID(pinned["result"])
        with states._transaction(write=True) as db:
            state, detail, checksum = _inspect(db, iid, rid, False)
            record = reviews._decision(db, decision_id)
            req, d = record.request, record.decision
            require(record.reviewer_role == "analyst"
                    and reviews._target(db, req) == state and reviews._latest(db, req)
                    and d.decision_id == decision_id and d.request_id == req.request_id
                    and d.review_type == req.review_type == "recovery_approval"
                    and d.decision == "approve" and reviews._versions(d) == reviews._versions(state)
                    and req.trace_event_id == detail.terminal_event_id and d.supersedes_id is None
                    and pinned["request"] == str(req.request_id) and human["decision"] == str(decision_id)
                    and human["record"] == digest(record.model_dump(mode="json"))
                    and pinned["target"] == human["target"] == _target(req, detail, checksum),
                    "approval mismatch")
            reviews._check_approval(state, d, req, ())
            r = detail.result
            # Project the separate decision without rewriting the saved A05 successor.
            approved = state.model_copy(update=dict(review_status="approved", decision_id=decision_id))
            case, binding = projection(approved, r.run_id, r, ms)
            approval = ApprovalTarget(decision_id=decision_id, result_id=rid,
                recommendation_version=r.recommendation_version, evidence_version=state.evidence_version,
                target_digest=a01.approval_digest(case))
            case, binding = projection(approved, r.run_id, r, ms, approval=approval)
            # Pure validated transition only. No specialist dispatch or text comparison.
            control = a01.decide(case, binding)
            require(control.next_action == "runtime_recheck")
            original = get_claim(state.claim_id).claim
            source, = detail.package.authorization.records
            change = r.correction
            require(original and original.claim_id == state.claim_id and original.authorization_reference is None
                    and source.source == change.source and change.proposed_value == source.authorization_id)
            copy = replace(original, authorization_reference=change.proposed_value)
            result = Simulation(req.request_id, decision_id, rid, pinned["target"], original, copy)
            retained._pins()
            finish(db, dict(simulation_only=True, target=result.target, decision=str(decision_id),
                            supervisor=control.next_action, case_digest=binding.digest,
                            decision_digest=digest(control.model_dump(mode="json")),
                            result=str(rid), difference=change.model_dump(mode="json"),
                            original_sha256=digest(asdict(original)), simulated=asdict(copy)))
    return result
