"""WP10C: one sequential, offline claim workflow. No live-store entry point."""
from datetime import UTC, datetime
from hashlib import sha256
import json
from time import monotonic_ns
from typing import TypedDict
from uuid import UUID, uuid4

from langgraph.graph import END, START, StateGraph
from langsmith import tracing_context

from backend import investigations as states, orchestration as ops, reviews, traceability
from backend.agents import a03_runtime, a04_runtime, a05_runtime
from backend.traceability import store as trace_store
from backend.contracts.review import HumanReviewDecision
from backend.tools import mock_correction as mock


def initialize():
    """Explicitly initialize only a new disposable store under the evaluation context."""
    ops.isolated()
    root = states._evaluation_root.get()
    ops.require(not (root / "investigations.db").exists(), "existing store")
    for init in (states.initialize, traceability.initialize, reviews.initialize, a03_runtime.initialize,
                 a04_runtime.initialize, a05_runtime.initialize, ops.initialize):
        init()
    (root / "offline-wp10c").touch(exist_ok=False)


def _root():
    ops.isolated()
    root = states._evaluation_root.get()
    ops.require((root / "offline-wp10c").is_file(), "uninitialized offline store")
    return root


def _history(run):
    """Read the qualified original only on a disposable copy, outside fresh case state."""
    ops.isolated()
    path = states._evaluation_root.get() / "investigations.db"
    pin = "cfc5000b122ca666af791aeb74927742da0f977a220d9453bfc305656955aa10"
    ops.require(path.resolve(strict=True) == path and path.stat().st_nlink == 1
                and sha256(path.read_bytes()).hexdigest() == pin, "unverified history")
    meta, = states.list_investigations()
    detail = ops.authorization(meta.investigation_id, meta.current_version)
    ops.require(detail.review_binding and detail.sufficiency == "sufficient"
                and sha256(path.read_bytes()).hexdigest() == pin)
    return {"outcome": dict(status="historical_inspection_only", source_sha256=pin,
                version=meta.current_version, result=detail.model_dump(mode="json"))}


class _Run(TypedDict, total=False):
    historical: bool
    claim: str
    iid: UUID
    version: int
    decision: UUID
    route: str
    outcome: dict


def _load(run):
    if run.get("historical"):
        return {"route": "history"}
    if "decision" in run:
        return {"route": "resume"}
    try:
        meta = ops.intake(run["claim"])
    except ops.Hold as exc:
        if str(exc) != "ineligible":
            raise
        return {"route": "end", "outcome": {"status": "suppressed"}}
    if isinstance(meta, ops.InspectionOnly):
        return {"route": "end", "outcome": dict(status="inspection_only",
                                                investigation_id=str(meta.investigation_id))}
    return dict(iid=meta.investigation_id, version=meta.current_version, route="propose")


def _propose(run):
    iid, v = run["iid"], run["version"]
    proposal = ops.propose(iid, v)
    if proposal.next_action == "propose":
        return {"route": "guard"}
    if proposal.next_action in ("clarify", "verify_document"):
        with ops.operation(iid, v, "clarification") as (finish, _, _):
            req = reviews.create_request(iid, expected_version=v, review_type="evidence_clarification")
            with states._transaction(write=True) as db:
                ops.require(reviews._latest(db, req))
                finish(db, dict(request=str(req.request_id), action=proposal.next_action,
                                target=ops.digest(req.model_dump(mode="json"))))
        return dict(route="end", outcome=dict(status=proposal.next_action,
                    request_id=str(req.request_id), reason=proposal.rationale))
    return dict(route="end", outcome=dict(status=proposal.next_action, reason=proposal.rationale))


def _guard(run):
    task = ops.check_proposal(run["iid"], run["version"])
    ops.require(task.case.claim_id == run["claim"])
    return {"route": task.objective}


def _dispatch(run):
    iid, v = run["iid"], run["version"]
    task = ops.check_proposal(iid, v)
    ops.require(task.objective == run["route"] and task.case.claim_id == run["claim"])
    if task.objective == "assess_claim":
        ops.capture_claim(iid, v)
    elif task.objective == "assess_authorization":
        parent = ops.load_claim(iid, v)
        with ops.operation(iid, v, "A03") as (finish, _, _):
            answer = a03_runtime.run_a03(iid, claim_id=task.case.claim_id,
                                         expected_version=v, upstream=parent)
            ops.require(answer.saved_version == v + 1 and answer.result_id
                        and ops.authorization(iid, v + 1) == answer.result)
            with states._transaction(write=True, operation="a03_done") as db:
                finish(db, dict(result=str(answer.result_id), invocation=str(answer.result.invocation_id)), v+1)
    else:
        ops.require(task.objective == "assess_recovery")
        auth = ops.authorization(iid, v)
        ops.require(auth.sufficiency == "sufficient" and auth.correspondence_checked
                    and not auth.review_binding and not auth.pending_documents)
        with ops.operation(iid, v, "A05") as (finish, ends, _):
            ops.require(ends["A03"][1]["invocation"] == str(auth.invocation_id))
            rid = a05_runtime.run_a05(iid, expected_version=v, claim_id=task.case.claim_id,
                                      evidence_version=task.case.evidence_version)
            detail = a05_runtime.get_assessment(rid, purpose="historical", investigation_id=iid,
                                               input_version=v, run_id=task.case.run_id).record
            with states._transaction(write=True) as db:
                finish(db, dict(result=str(rid), disposition=detail.result.disposition),
                       detail.saved_version or v)
        if detail.result.disposition != "supported":
            return dict(route="end", outcome=dict(status=detail.result.disposition, result_id=str(rid)))
        # The approved adapter validates A01's await_approval without adding a later
        # specialist trace that would invalidate A05's current-review receipt.
        req, change, pin = mock.request_correction(iid, v+1, rid)
        return dict(version=v+1, route="end", outcome=dict(status="await_approval",
                    result_id=str(rid), request_id=str(req.request_id), target=pin,
                    change=change.model_dump(mode="json")))
    return dict(version=v+1, route="propose")


def _details(db, meta, ends):
    """Read existing results only. A shared snapshot cannot replace a lost detail."""
    iid = meta.investigation_id
    a05_runtime._pins()
    a05_runtime._schema(db)
    ops.require({"A02", "A03", "decision/1", "decision/2", "decision/3"} <= ends.keys(),
                "missing specialist or supervisor receipt")
    version, payload = ends["A02"]
    claim = ops.A02Result.model_validate_json(payload)
    ops._check_claim(db, iid, claim, version)
    v, link = ends["A03"]
    auth = a03_runtime._get_result(db, iid, version=v, invocation_id=UUID(link["invocation"]),
                                  result_id=UUID(link["result"]), historical=True)
    ops.require(v == version + 1 and not auth.review_binding
                and states._snapshot(db, meta, v) == a03_runtime._successor(
                    states._snapshot(db, meta, version), auth), "unexpected A03 lineage")
    events = trace_store._timeline(db, iid, meta.run_id)
    if "A05" in ends and (not events or events[-1].agent_id != "A05"
                         or events[-1].output_ref != ends["A05"][1]["result"]):
        raise ops.MissingTerminalTrace("missing or displaced A05 terminal trace")
    starts = [e.attempt_id for e in events if e.status == "running"]
    terminals = [e.attempt_id for e in events if e.status != "running"]
    ops.require(len(starts) == len(set(starts)) and sorted(starts) == sorted(terminals),
                "unpaired execution trace")
    for step, (_, receipt) in ends.items():
        if step.startswith("decision/"):
            attempt = UUID(receipt["attempt"])
            pair = [e for e in events if e.attempt_id == attempt and e.agent_id == "A01"]
            ops.require(len(pair) == 2 and pair[-1].status == "succeeded", "missing A01 trace")
            folder = _root() / str(attempt)
            source = folder / str(UUID(pair[0].input_ref))
            output = folder / str(UUID(pair[-1].output_ref))
            ops.require(all(path.is_file() and path.resolve(strict=True) == path and path.stat().st_nlink == 1
                            for path in (source, output, folder / "output.sha256")),
                        "missing supervisor artifact")
            raw = output.read_bytes()
            ops.require(sha256(source.read_bytes()).hexdigest() == receipt["binding"]
                        and sha256(raw).hexdigest() == (folder / "output.sha256").read_text(encoding="ascii")
                        and json.loads(raw) == receipt["decision"],
                        "unverified supervisor receipt")
    return claim, auth


def _checkpoint(iid, v=None, *, inspect=False):
    try:
        return _read_checkpoint(iid, v, inspect)
    except ops.Hold:
        raise
    except (OSError, LookupError, ValueError, RuntimeError, TypeError) as exc:
        raise ops.Hold("unverified checkpoint: " + type(exc).__name__) from exc


def _read_checkpoint(iid, v, inspect):
    with states._transaction(operation="checkpoint") as db:
        key = states._key(iid)
        meta = states._get(db, key)
        starts, ends, _ = ops._journal(db, key)
        ops.require(starts.keys() == ends.keys(), "interrupted: " + ",".join(sorted(starts.keys() ^ ends.keys())))
        terminal = {"mock", "resolution"} & ends.keys()
        if inspect:
            v = meta.current_version
        ops.require(meta.active and meta.current_version == states._positive(v)
                    and (inspect or not terminal), "stale or finished")
        stage = "review" if "review" in ends else "clarification"
        ops.require(stage in ends and ends[stage][0] == v, "no current pause")
        pin = ends[stage][1]
        req = reviews._request(db, UUID(pin["request"]))
        ops.require(req.investigation_id == iid and reviews._latest(db, req), "foreign or superseded request")
        state = reviews._target(db, req)
        claim, auth = _details(db, meta, ends)
        human = ends.get("human")
        row = db.execute("SELECT decision_id FROM review_decisions WHERE request_id=?",
                         (str(req.request_id),)).fetchone()
        ops.require(row == ((human[1]["decision"],) if human else None), "unbound review decision")
        record = reviews._decision(db, UUID(row[0])) if row else None
        if record:
            ops.require(record.reviewer_role == "analyst" and record.request == req
                        and human[0] == v and ops.digest(record.model_dump(mode="json")) == human[1]["record"],
                        "unverified decision")
        if stage == "clarification":
            ops.require("A05" not in ends and pin["target"] == ops.digest(req.model_dump(mode="json")))
        else:
            ops.require("A05" in ends and ends["A05"][1]["result"] == pin["result"])
        if not inspect:
            return req, pin, human
        assessment = None
        if stage == "review":
            _, assessment, checksum = mock._inspect(db, iid, UUID(pin["result"]), False)
            ops.require(pin["target"] == mock._target(req, assessment, checksum)
                        and req.trace_event_id == assessment.terminal_event_id)
        status = "decision_recorded" if record else "awaiting_review"
        outcome = None
        if terminal:
            ops.require(len(terminal) == 1 and record, "ambiguous outcome")
            step, = terminal
            version, outcome = ends[step]
            ops.require(version == v and outcome["decision"] == row[0])
            if step == "mock":
                ops.require(assessment and record.decision.decision == "approve"
                            and outcome["simulation_only"] and outcome["target"] == pin["target"]
                            and outcome["result"] == pin["result"]
                            and outcome["difference"] == assessment.result.correction.model_dump(mode="json"))
                status = "simulated_only"
            else:
                status = "rejected" if record.decision.decision == "reject" else "clarification_held"
                ops.require(record.decision.decision != "approve" and outcome["status"] == status)
        return dict(status=status, state=state, claim=claim, authorization=auth, assessment=assessment,
                    request=req, target=pin.get("target") if assessment else None,
                    decision=record, outcome=outcome)


def recover(investigation_id: UUID):
    """Inspection only. Never infer a missing commit or confer permission to resume."""
    _root()
    try:
        return _checkpoint(investigation_id, inspect=True)
    except ops.Hold as exc:
        return dict(status="held", reason=str(exc))
    except Exception as exc:
        return dict(status="held", reason="unverified checkpoint: " + type(exc).__name__)


def _review(decision, role, target):
    iid, v = decision.investigation_id, decision.investigation_version
    ops.require(role == "analyst", "unauthorized reviewer role")
    req, pin, prior = _checkpoint(iid, v)
    ops.require(not prior and decision.request_id == req.request_id
                and reviews._versions(decision) == reviews._versions(req)
                and req.review_type == decision.review_type)
    if req.review_type == "recovery_approval":
        ops.require(target == pin["target"] and decision.decision in ("approve", "reject"))
        return mock.record_review(decision, target, reviewer_role=role)
    ops.require(target is None)
    with ops.operation(iid, v, "human") as (finish, _, _):
        record = reviews.record_decision(decision, reviewer_role=role)
        with states._transaction(write=True) as db:
            ops.require(record.request == req and reviews._latest(db, req))
            finish(db, dict(record=ops.digest(record.model_dump(mode="json")),
                            decision=str(decision.decision_id)))
    return record


def _resume(run):
    iid, v, did = run["iid"], run["version"], run["decision"]
    req, _, human = _checkpoint(iid, v)
    ops.require(human and human[0] == v and human[1]["decision"] == str(did), "no bound decision")
    record = reviews.get_decision(did)
    ops.require(record.request == req and record.decision.decision_id == did
                and human[1]["record"] == ops.digest(record.model_dump(mode="json")))
    if req.review_type == "recovery_approval" and record.decision.decision == "approve":
        result = mock.prepare_mock_corrected_claim(iid, v, did)
        return {"outcome": dict(status="simulated_only", target=result.target,
                                result_id=str(result.result_id), decision_id=str(did))}
    # Clarification cannot supply trusted new evidence or lift D41/BR06.
    status = "rejected" if record.decision.decision == "reject" else "clarification_held"
    with ops.operation(iid, v, "resolution") as (finish, _, _):
        with states._transaction(write=True) as db:
            ops.require(reviews._latest(db, req) and reviews._decision(db, did) == record)
            finish(db, dict(status=status, decision=str(did)))
    return {"outcome": dict(status=status, decision_id=str(did))}


def _graph():
    graph = StateGraph(_Run)
    for name, node in (("load", _load), ("history", _history), ("propose", _propose), ("guard", _guard),
                       ("dispatch", _dispatch), ("resume", _resume)):
        graph.add_node(name, node)
    graph.add_edge(START, "load")
    for name, choices in (("load", ["propose", "resume", "history"]), ("propose", ["guard"]),
                          ("dispatch", ["propose"])):
        graph.add_conditional_edges(name, lambda s: s["route"], {**{c: c for c in choices}, "end": END})
    graph.add_edge("guard", "dispatch")
    graph.add_edge("resume", END)
    graph.add_edge("history", END)
    return graph.compile()


def _invoke(command, **inputs):
    root = _root()
    log = root / ("run-" + str(uuid4()) + ".jsonl")
    with log.open("x", encoding="utf-8") as file:
        def event(kind, **data):
            print(json.dumps(dict(utc=datetime.now(UTC).isoformat(), event=kind, **data),
                             default=str), file=file, flush=True)
        if command == "review":
            event(command, request=inputs["decision"].request_id, decision=inputs["decision"].decision_id)
        else:
            event(command, **inputs)
        try:
            with tracing_context(enabled=False), ops.active_clock.set([monotonic_ns()]):
                if command == "review":
                    record = _review(**inputs)
                    event("recorded", decision=record.decision.decision_id)
                    return record
                final = {}
                for update in _graph().stream(inputs, config={"recursion_limit": 32}, stream_mode="updates"):
                    for name, changes in update.items():
                        final.update(changes)
                        event(name, **changes)
                outcome = final["outcome"]
                if "iid" in final or "iid" in inputs:
                    outcome.update(investigation_id=str(final.get("iid", inputs.get("iid"))),
                                   version=final.get("version", inputs.get("version")))
                event("end", **outcome)
                return outcome
        except Exception as error:
            event("stopped", error=type(error).__name__)
            raise


def investigate(claim_id):
    return _invoke("start", claim=claim_id)


def inspect_history():
    """D41 is a separate read-only graph path. No input binding to a new case."""
    ops.isolated()
    with tracing_context(enabled=False):
        return _graph().invoke({"historical": True}, config={"recursion_limit": 4})["outcome"]


def review(decision: HumanReviewDecision, *, reviewer_role: str, target=None):
    """Store an explicit human decision only. Never resume implicitly."""
    return _invoke("review", decision=decision, role=reviewer_role, target=target)


def resume(investigation_id: UUID, expected_version: int, decision_id: UUID):
    return _invoke("resume", iid=investigation_id, version=expected_version, decision=decision_id)
