"""Isolated operations shared by standalone tests and the WP10C offline graph."""
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256
import json
from pathlib import Path
from time import monotonic_ns
from uuid import UUID, uuid4

from backend import investigations as states, reviews
from backend.agents import a01, a02_runtime, a03_runtime, a04_runtime, a05_runtime
from backend.contracts import InvestigationState
from backend.contracts.a02 import A02Result
from backend.tools.claims import get_claim
from backend.tools.structured import get_remittance, get_patient, get_encounter
from backend.tools.supervisor import Binding, SupervisorCase, POLICY

# Single append-only journal. A committed start with no outcome is never replayable.
SCHEMA = (
    """CREATE TABLE workflow_events (
        investigation_id TEXT NOT NULL REFERENCES investigations(investigation_id),
        step TEXT NOT NULL, phase TEXT NOT NULL CHECK(phase IN ('start','done','failed')),
        version INTEGER NOT NULL, utc TEXT NOT NULL, elapsed_ns INTEGER NOT NULL CHECK(elapsed_ns>=0),
        payload TEXT NOT NULL, digest TEXT NOT NULL,
        PRIMARY KEY(investigation_id,step,phase),
        FOREIGN KEY(investigation_id,version) REFERENCES snapshots(investigation_id,version)
    ) STRICT, WITHOUT ROWID""",
    """CREATE TRIGGER workflow_no_update BEFORE UPDATE ON workflow_events
       BEGIN SELECT RAISE(ABORT,'immutable workflow'); END""",
    """CREATE TRIGGER workflow_no_delete BEFORE DELETE ON workflow_events
       BEGIN SELECT RAISE(ABORT,'immutable workflow'); END""",
    """CREATE TRIGGER workflow_no_replace BEFORE INSERT ON workflow_events
       WHEN EXISTS(SELECT 1 FROM workflow_events WHERE investigation_id=NEW.investigation_id
       AND step=NEW.step AND (phase=NEW.phase OR phase!='start'))
       BEGIN SELECT RAISE(ABORT,'duplicate workflow step'); END""",
)
LIMIT_NS = 60_000_000_000
# Include intake, graph routing and guards in the next durable operation's charge.
# Each explicit invocation starts a new clock, excluding human wait.
active_clock = ContextVar("active_clock", default=None)
STEPS = frozenset({"A02", "A03", "reassessment", "A05", "review", "human", "mock",
                   "clarification", "resolution"})


class Hold(ValueError):
    """No authority to proceed."""


class MissingTerminalTrace(Hold):
    """The persisted assessment has no matching final audit event."""


def require(ok, reason="invalid lineage"):
    if not ok:
        raise Hold(reason)


def isolated():
    root = states._evaluation_root.get()
    require(root is not None and root.resolve(strict=True) == root
            and root != Path(__file__).resolve().parents[1] / "runtime", "isolated store required")


def _schema(db):
    sql = {row[0] for row in db.execute(
        "SELECT sql FROM sqlite_schema WHERE tbl_name='workflow_events' AND sql IS NOT NULL")}
    require(sql == set(SCHEMA), "workflow schema mismatch")


def initialize():
    isolated()
    with states._transaction(write=True) as db:
        if not db.execute("SELECT 1 FROM sqlite_schema WHERE name='workflow_events'").fetchone():
            for sql in SCHEMA:
                db.execute(sql)
        _schema(db)


def digest(value):
    return sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _append(db, key, step, phase, version, elapsed, data):
    row = (key, step, phase, version, datetime.now(UTC).isoformat(), elapsed, json.dumps(data))
    db.execute("INSERT INTO workflow_events VALUES (?,?,?,?,?,?,?,?)", (*row, digest(row)))


def _journal(db, key):
    _schema(db)
    starts, ends = {}, {}
    spent = 0
    for row in db.execute("SELECT * FROM workflow_events WHERE investigation_id=?", (key,)):
        _, step, phase, version, _, elapsed, payload, seal = row
        require(seal == digest(row[:-1]), "damaged workflow")
        if phase == "failed":
            raise Hold(f"failed or damaged workflow: {step} ({json.loads(payload)['error']})")
        spent += elapsed
        (starts if phase == "start" else ends)[step] = (version, json.loads(payload))
    require(spent < LIMIT_NS, "active time exhausted")
    return starts, ends, spent


def _decision_step(step):
    # Review and mock each perform one validated control decision.
    return step.startswith("decision/") or step in ("review", "mock")


@contextmanager
def operation(iid, version, step):
    """Separate durable admission and atomic local outcome. Never keep a lock over an agent."""
    isolated()
    key = states._key(iid)
    clock = active_clock.get()
    began = clock[0] if clock is not None else monotonic_ns()
    with states._transaction(write=True, operation="workflow_start") as db:
        meta = states._get(db, key)
        require(meta.active and meta.current_version == states._positive(version), "stale operation")
        starts, ends, spent = _journal(db, key)
        require(starts.keys() == ends.keys() and step not in starts, "duplicate or interrupted")
        require(step in STEPS or step == f"decision/{version}", "unknown operation")
        if _decision_step(step):
            require(sum(map(_decision_step, starts)) < 8, "decision limit")
        require(monotonic_ns() - began + spent < LIMIT_NS, "active time exhausted")
        _append(db, key, step, "start", version, 0, {"run": str(meta.run_id)})
    try:
        def finish(db, data, successor=version):
            current = states._get(db, key)
            require(current.active and current.current_version == successor and current.run_id == meta.run_id)
            now = monotonic_ns()
            elapsed = now - began
            require(spent + elapsed < LIMIT_NS, "active time exhausted")
            _append(db, key, step, "done", successor, elapsed, data)
            if clock is not None:
                clock[0] = now
        remaining = LIMIT_NS - spent - (monotonic_ns() - began)
        require(remaining >= 1_000_000, "active time exhausted")
        yield finish, ends, remaining // 1_000_000
    except Exception as exc:
        try:
            with states._transaction(write=True, operation="workflow_failure") as db:
                _append(db, key, step, "failed", version, monotonic_ns() - began,
                        {"error": type(exc).__name__})
        except states.StorageError:
            # Already diagnosed by the transaction. Keep the original failure and its cause.
            exc.add_note("Workflow failure receipt could not be persisted.")
        raise


@dataclass(frozen=True)
class InspectionOnly:
    investigation_id: UUID


def intake(claim_id) -> states.Investigation | InspectionOnly:
    """Record even suppressed starts without inventing an investigation."""
    isolated()
    attempt = states._evaluation_root.get() / str(uuid4())
    attempt.mkdir(mode=0o700)
    key = claim_id if type(claim_id) is str else ""
    (attempt / "intake.json").write_text(json.dumps(dict(
        claim_sha256=digest(key), utc=datetime.now(UTC).isoformat())))
    try:
        meta = _start(claim_id)
    except states.ActiveClaimConflict as exc:
        (attempt / "end.json").write_text(json.dumps(dict(
            status="inspection_only", investigation=str(exc.investigation_id),
            utc=datetime.now(UTC).isoformat())))
        return InspectionOnly(exc.investigation_id)
    except Exception as exc:
        (attempt / "end.json").write_text(json.dumps(dict(
            status="stopped", reason=str(exc) if isinstance(exc, Hold) else type(exc).__name__,
            utc=datetime.now(UTC).isoformat())))
        raise
    (attempt / "end.json").write_text(json.dumps(dict(
        status="created", investigation=str(meta.investigation_id), utc=datetime.now(UTC).isoformat())))
    return meta


def _start(claim_id):
    a05_runtime._pins()
    claim = get_claim(claim_id).claim
    require(claim and claim.claim_id == claim_id, "unknown claim")
    patient, encounter = get_patient(claim.member_id), get_encounter(claim.encounter_id)
    require(patient.status == encounter.status == "ok"
            and len(patient.matches) == len(encounter.matches) == 1)
    person, visit = patient.matches[0].record, encounter.matches[0].record
    require(person.patient_id == visit.patient_id and person.payer_id == claim.payer_id
            and visit.service_date == claim.service_date and visit.procedure_code == claim.procedure_code
            and visit.facility_id == claim.facility_id, "claim context mismatch")
    rem = get_remittance(claim_id)
    require(rem.status == "ok" and len(rem.matches) == 1, "ambiguous remittance")
    row = rem.matches[0].record
    require(row.payer_id == claim.payer_id and row.claim_id == claim_id, "identity mismatch")
    require(row.adjudication_status == "DENIED" and row.denial_category == "AUTHORIZATION"
            and max(0, claim.expected_payment_cents - row.paid_amount_cents) >=
            a01.get_investigation_policy(POLICY)["min_exposure_cents"], "ineligible")
    # Existing active_claim index and transactional check arbitrate concurrent starts.
    return states.create_investigation(InvestigationState(claim_id=claim_id, investigation_version=1,
        evidence_version=1, status="pending", evidence_status="missing"))


def capture_claim(iid, version):
    """One A02 only. Preserve its actual result, never synthesize it from a snapshot."""
    with operation(iid, version, "A02") as (finish, _, _):
        a05_runtime._pins()
        require(version == 1 and not states.get_state(iid).task_ids, "initial claim only")
        with states._transaction() as db:
            meta = states._get(db, str(iid))
            require(not any(e.agent_id == "A02" for e in a05_runtime._events(db, meta)),
                    "prior A02 attempt")
        execution = a02_runtime.run_a02(iid, expected_version=version)
        require(execution.saved_version == version + 1)
        result = execution.result
        with states._transaction(write=True) as db:
            _check_claim(db, iid, result, execution.saved_version)
            finish(db, result.model_dump_json(), execution.saved_version)
    return result


def _check_claim(db, iid, result, version):
    meta = states._get(db, str(iid))
    before = states._snapshot(db, meta, version - 1)
    after = states._snapshot(db, meta, version)
    require(result.investigation_id == iid and result.claim_id == meta.claim_id
            and result.investigation_version + 1 == version
            and after == a02_runtime._snapshot(before, result))
    events = [e for e in a05_runtime._events(db, meta) if e.invocation_id == result.invocation_id]
    require(len(events) == 2 and events[0].status == "running" and events[1].status == result.status
            and events[0].attempt_id == events[1].attempt_id and events[1].evidence == result.evidence
            and all(e.agent_id == "A02" and e.task_id == result.task_id for e in events))


def load_claim(iid, version):
    isolated()
    a05_runtime._pins()
    with states._transaction() as db:
        meta = states._get(db, states._key(iid))
        starts, ends, _ = _journal(db, str(iid))
        require(meta.active and version == meta.current_version and starts.keys() == ends.keys()
                and "A02" in ends and ends["A02"][0] == version)
        r = A02Result.model_validate_json(ends["A02"][1])
        _check_claim(db, iid, r, version)
        require(r.status == "succeeded" and r.business_outcome == "authorization_investigation_warranted")
        return r


def authorization(iid, version):
    """Inspect current stored A03 detail. Never invoke a specialist or transplant a review."""
    isolated()
    a05_runtime._pins()
    meta = states.get_investigation(iid)
    require(meta.active and meta.current_version == version)
    with states._transaction() as db:
        row = db.execute("SELECT invocation_id,result_id FROM a03_results WHERE investigation_id=? AND version=?",
                         (str(iid), version)).fetchone()
    require(row)
    keys = dict(version=version, invocation_id=UUID(row[0]), result_id=UUID(row[1]))
    r = a03_runtime.get_result(iid, **keys)
    if r.review_binding:
        require(r.review_binding == a04_runtime.get_review_binding(iid, **keys))
    return r


def projection(state, run, result, time_ms, *, approval=None):
    case = SupervisorCase(state=state, run_id=run, active=True, policy_digest=POLICY,
        new_case=not state.task_ids, duplicate_start=False, repeated_task=False,
        tasks_left=1, retries_left=1, time_left_ms=time_ms, result=result, approval=approval)
    binding = Binding(claim_id=state.claim_id, investigation_id=state.investigation_id,
        run_id=run, investigation_version=state.investigation_version,
        evidence_version=state.evidence_version, digest=case.digest())
    return case, binding


def propose(iid, version):
    """Audited offline proposal only. A04 is never an executable target."""
    isolated()
    s = states.get_state(iid)
    require(s.investigation_version == version and not s.recommendation_version)
    step = f"decision/{version}"
    with operation(iid, version, step) as (finish, ends, ms):
        result = None
        if s.task_ids:
            if "A02" in ends and ends["A02"][0] == version:
                with states._transaction() as db:
                    result = A02Result.model_validate_json(ends["A02"][1])
                    _check_claim(db, iid, result, version)
            else:
                result = authorization(iid, version)
        case, binding = projection(s, states.get_investigation(iid).run_id, result, ms)
        attempt = uuid4()
        proposal = a01.run_supervisor(case, binding, attempt_id=attempt)
        a01.validate_transition(case, binding, proposal)
        with states._transaction(write=True) as db:
            require(states._snapshot(db, states._get(db, str(iid)), version) == s)
            finish(db, dict(attempt=str(attempt), binding=binding.digest,
                            decision=proposal.model_dump(mode="json")))
    return proposal


def check_proposal(iid, version):
    """Re-read an audited decision for admission checks. No dispatch or durable authority."""
    isolated()
    a05_runtime._pins()
    with states._transaction() as db:
        key = states._key(iid)
        meta = states._get(db, key)
        starts, ends, _ = _journal(db, key)
        step = f"decision/{version}"
        require(meta.active and meta.current_version == version and starts.keys() == ends.keys()
                and step in ends, "stale or interrupted")
        saved = ends[step][1]
        attempt = UUID(saved["attempt"])
        events = a05_runtime._events(db, meta)
        require(len(events) >= 2)
        first, last = events[-2:]
        require(first.agent_id == last.agent_id == "A01" and first.status == "running"
                and last.status == "succeeded" and first.invocation_id == last.invocation_id
                and first.attempt_id == last.attempt_id == attempt and first.task_id == last.task_id)
        folder = states._evaluation_root.get() / str(attempt)
        def read(name):
            path = folder / str(UUID(name))
            require(path.resolve(strict=True) == path and path.stat().st_nlink == 1)
            return path.read_bytes()
        case = SupervisorCase.model_validate_json(read(first.input_ref))
        proposal = a01.SupervisorDecision.model_validate_json(read(last.output_ref))
        require(case.run_id == meta.run_id and case.state == states._snapshot(db, meta, version)
                and case.digest() == saved["binding"] and proposal.model_dump(mode="json") == saved["decision"]
                and proposal.next_action == "propose" and proposal.target_agent not in starts
                and proposal.target_agent in ("A02", "A03", "A05"))
        binding = Binding(claim_id=meta.claim_id, investigation_id=iid, run_id=meta.run_id,
            investigation_version=version, evidence_version=case.state.evidence_version,
            digest=saved["binding"])
        a01.validate_transition(case, binding, proposal)
        return proposal.task_request
