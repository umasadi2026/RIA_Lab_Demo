"""Local synthetic workbench boundary. No operational store or model dispatch."""
from dataclasses import asdict
from datetime import UTC, datetime
from hashlib import sha256
import json
import os
from pathlib import Path
from threading import Lock
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import Depends, Header, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi_offline import FastAPIOffline
from pydantic import BaseModel, ConfigDict, Field, StrictBool, UUID4
from starlette.concurrency import run_in_threadpool

from backend import investigations as states, orchestration as ops, reviews, traceability, workflow
from backend.agents import a01, a05_runtime
from backend.contracts.a03 import AuthorizationCandidate
from backend.contracts import EvidenceReference, HumanReviewDecision
from backend.contracts.a05 import ProposedCorrection
from backend.contracts.common import ClaimID, Text
from backend.tools import claims, rules, sources, structured
from backend.traceability import store as trace_store
from backend.tools.validation import Check

_PARENT = Path(__file__).resolve().parents[1] / "runtime"
# Single local server. Keep competing decision requests out of the interval
# between checkpoint inspection, the backend commits and the response read.
# SQLite and the workflow remain the authority even after a restart.
_decision_lock = Lock()
_gate = Lock()
_writers = 0
_resetting = False


class Problem(BaseModel):
    code: str
    message: str


app = FastAPIOffline(title="SemantiQ Weave | Synthetic investigations", version="1.0",
                     redoc_url=None, swagger_ui_parameters={"validatorUrl": None},
                     responses={code: {"model": Problem} for code in (403, 404, 409, 422, 503, 504)},
                     description="Local analyst demonstration. All corrections are simulations. "
                                 "Review and resume are separate. Reload the case after any interruption.")


class Conflict(Exception):
    def __init__(self, code="transition", message="Step unavailable. Reload the case and check its activity.", status=409):
        self.problem = Problem(code=code, message=message)
        self.status = status


def _error(code, message, status):
    return JSONResponse(Problem(code=code, message=message).model_dump(), status_code=status)


@app.exception_handler(RequestValidationError)
async def invalid(request, exc):
    return _error("invalid_request", "Check the claim, identifiers, versions and required fields.", 422)


def _selection():
    # A committed receipt is the switch. Never reconstruct the selection from store contents.
    previous = "initial"
    generation = 0
    for receipt in sorted(p for p in _PARENT.iterdir() if p.name.startswith("wp13-selected-") and p.suffix == ".json"):
        generation += 1
        if (receipt.name != f"wp13-selected-{generation:08}.json" or receipt.resolve() != receipt
                or receipt.stat().st_nlink != 1):
            raise states.StorageError()
        data = json.loads(receipt.read_bytes())
        if data["previous"] != previous or data["status"] != "committed":
            raise states.StorageError()
        previous = str(UUID(data["session_id"]))
    return generation, previous


def _session():
    name = states._evaluation_root.get().name
    return "initial" if name == "wp12_demo" else name.removeprefix("wp13_")


def _store(initialize=False, *, fresh=None):
    if not isinstance(_PARENT, Path) or _PARENT.resolve(strict=True) != _PARENT:
        raise states.StorageError()
    session = fresh or _selection()[1]
    if initialize and not fresh and session != "initial":
        raise states.StorageError()
    root = _PARENT / ("wp12_demo" if session == "initial" else "wp13_" + str(UUID(session)))
    if root.is_symlink() or root.is_junction() or root.resolve() != root or root == states._RUNTIME:
        raise states.StorageError()
    if initialize:
        root.mkdir(exist_ok=False)
        with states._evaluation_root.set(root):
            workflow.initialize()
    for name in ("offline-wp10c", "investigations.db"):
        path = root / name
        if not path.is_file() or path.resolve(strict=True) != path or path.stat().st_nlink != 1:
            raise states.StorageError()
    with states._evaluation_root.set(root), states._transaction() as db:
        ops._schema(db)
        a05_runtime._schema(db)
        sql = {r[0] for r in db.execute("SELECT sql FROM sqlite_schema")}
        if not set(states._SCHEMA) <= sql:
            raise states.StorageError()
        fingerprint = ops.digest(sorted(sql - {None}))
    marker = root / "wp12-schema.sha256"
    if initialize:
        with marker.open("x", encoding="ascii") as f:
            f.write(fingerprint)
    if (marker.resolve(strict=True) != marker or marker.stat().st_nlink != 1
            or marker.read_text(encoding="ascii") != fingerprint):
        raise states.StorageError()
    return root


def _audit(path, **record):
    with path.open("x", encoding="utf-8") as f:
        json.dump(dict(utc=datetime.now(UTC).isoformat(), **record), f)
        f.flush()
        os.fsync(f.fileno())


class Reset(BaseModel):
    model_config = ConfigDict(extra="forbid")
    session_id: str
    confirm: StrictBool


class ResetResult(BaseModel):
    session_id: UUID4
    status: Literal["reset"] = "reset"


def _validate_fresh(root):
    with states._evaluation_root.set(root):
        with states._transaction() as db:
            if (db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]
                    or db.execute("PRAGMA foreign_key_check").fetchall()):
                raise states.StorageError()
            for table in ("investigations", "snapshots", "review_requests", "review_decisions",
                          "trace_events", "workflow_events", "a03_results", "a04_results", "a05_results"):
                if db.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone():
                    raise states.StorageError()
        rows = cases()
        if (len(rows) != 10 or sum(r.adjudication_status == "DENIED" for r in rows) != 8
                or sum(r.adjudication_status == "PAID" for r in rows) != 2):
            raise states.StorageError()


@app.post("/demo/reset")
def reset(body: Reset, request: Request) -> ResetResult:
    """Confirm the current session. Earlier stores remain separate and read-only to the API."""
    global _resetting
    if not body.confirm:
        raise Conflict("confirmation", "Explicit reset confirmation is required.", 422)
    with _gate:
        if _resetting or _writers:
            raise Conflict("busy", "Wait for the current operation to finish.")
        _resetting = True
    try:
        generation, previous = _selection()
        if body.session_id != previous or previous != _session():
            raise Conflict("stale_session", "Reload the active demonstration.")
        uid = request.state.attempt
        root = _store(True, fresh=str(uid))
        _validate_fresh(root)
        result = ResetResult(session_id=uid)
        pending = _PARENT / f"wp13-{uid}.pending"
        _audit(pending, status="committed", previous=previous, session_id=str(uid))
        pending.rename(_PARENT / f"wp13-selected-{generation+1:08}.json")
        return result
    finally:
        with _gate:
            _resetting = False


def _bind_session(session: Annotated[str | None, Header(alias="X-Demo-Session",
                  description="Current session from /cases. Required after the first reset.")] = None):
    if (session if session is not None else "initial") != _session():
        raise Conflict("stale_session", "Reload the active demonstration.")


@app.middleware("http")
async def local_only(request: Request, call_next):
    global _writers
    if (request.url.hostname not in ("localhost", "127.0.0.1", "::1")
            or not request.client or request.client.host not in ("127.0.0.1", "::1")
            or request.headers.get("origin", str(request.base_url).rstrip("/")) != str(request.base_url).rstrip("/")):
        return _error("local_only", "Use the local workbench address.", 403)
    if (request.url.path in ("/docs", "/docs/oauth2-redirect", "/openapi.json")
            or request.url.path.startswith("/static-offline-docs/")):
        return await call_next(request)
    resetting = request.method == "POST" and request.url.path == "/demo/reset"
    writing = request.method == "POST" and not resetting
    if writing:
        with _gate:
            if _resetting:
                return _error("busy", "A reset is in progress. Reload the case list.", 409)
            _writers += 1
    try:
        if resetting:
            if not isinstance(_PARENT, Path) or _PARENT.resolve(strict=True) != _PARENT:
                raise states.StorageError()
            uid = request.state.attempt = uuid4()
            _audit(_PARENT / f"wp13-{uid}.start", attempt=str(uid), status="requested")
        with states._correlation.set(uuid4()):
            response = await _handle(request, call_next)
        if resetting and response.status_code != 200:
            _audit(_PARENT / f"wp13-{uid}.failed", attempt=str(uid), status="failed", http=response.status_code)
        return response
    except Exception:
        return _error("storage", "Demo state unavailable. Inspect the current session.", 503)
    finally:
        if writing:
            with _gate:
                _writers -= 1


async def _handle(request, call_next):
    query = request.query_params
    if query and (request.method != "GET" or request.url.path == "/cases"
                  or list(query) != ["investigation_id"] or len(query.multi_items()) != 1):
        return await invalid(request, None)
    try:
        root = await run_in_threadpool(_store)
    except Exception:
        return _error("storage", "Demo storage is unavailable. Ask the operator to check it.", 503)
    try:
        with states._evaluation_root.set(root):
            response = await call_next(request)
            response.headers["Cache-Control"] = "no-store"
            return response
    except Conflict as exc:
        return JSONResponse(exc.problem.model_dump(), status_code=exc.status)
    except (states.VersionConflict, reviews.StaleReview):
        return _error("stale", "Review information has changed. Reload the case.", 409)
    except (ops.Hold, reviews.ReviewError, states.InvestigationConflict):
        return _error("transition", "Step unavailable. Check the latest decision and activity.", 409)
    except TimeoutError:
        return _error("timeout", "Time limit reached. Inspect activity before continuing.", 504)
    except Exception:
        return _error("unavailable", "Investigation unavailable. Check activity before continuing.", 503)


class Bound(BaseModel):
    model_config = ConfigDict(extra="forbid")
    investigation_id: UUID4
    investigation_version: Annotated[int, Field(strict=True, gt=0)]
    evidence_version: Annotated[int, Field(strict=True, gt=0)]


class Review(Bound):
    request_id: UUID4
    recommendation_version: Annotated[int, Field(strict=True, gt=0)] | None = None
    target: Annotated[str, Field(pattern="^[a-f0-9]{64}$")] | None = None
    decision: Literal["approve", "reject", "clarify", "request_evidence", "escalate"]
    reason: Text
    evidence_reviewed: StrictBool = Field(description="Confirm review of all listed evidence for approval or clarification.")


class Resume(Bound):
    decision_id: UUID4


class Candidate(BaseModel):
    session_id: str
    patient_name: str
    payer_id: str
    procedure_code: str
    procedure_description: str
    billed_amount_cents: int
    outstanding_cents: int
    status: str
    next_step: str
    allowed_actions: list[str]
    claim_id: ClaimID
    claim_status: str
    adjudication_status: str
    paid_amount_cents: int
    service_date: str
    expected_payment_cents: int
    investigation_id: UUID | None


class Original(BaseModel):
    patient: structured.Patient
    encounter: structured.Encounter
    claim: claims.Claim
    remittance: structured.Remittance


class Simulation(BaseModel):
    simulated_claim: claims.Claim
    difference: ProposedCorrection
    decision_id: UUID
    result_id: UUID
    original_sha256: str
    simulation_only: Literal[True] = True


class Case(Candidate):
    original: Original
    run_id: UUID | None = None
    claim_finding: str | None = None
    authorization_outcome: str | None = None
    authorization_finding: str | None = None
    gaps: tuple[str, ...] | None = None
    conflicts: tuple[str, ...] | None = None
    pending_documents: tuple[str, ...] | None = None
    recommendation: str | None = None
    result_id: UUID | None = None
    review_event_id: UUID | None = None
    decision_time: datetime | None = None
    reviewer: str | None = None
    simulation: Simulation | None = None
    investigation_version: int | None = None
    evidence_version: int | None = None
    request_id: UUID | None = None
    review_type: str | None = None
    recommendation_version: int | None = None
    decision_id: UUID | None = None
    decision: str | None = None
    target: str | None = None
    potential_exposure_cents: int | None = None
    correction: ProposedCorrection | None = None
    simulation_only: Literal[True] = True


class Event(BaseModel):
    timestamp: datetime
    step: str
    status: str
    reference: str
    agent: str | None = None
    kind: str
    trace_sequence: int | None = None
    task_id: UUID | None = None
    parent_task_id: UUID | None = None
    invocation_id: UUID | None = None
    parent_invocation_id: UUID | None = None
    attempt_id: UUID | None = None
    input_ref: str | None = None
    output_ref: str | None = None
    evidence: tuple[EvidenceReference, ...] | None = None
    error_code: str | None = None
    duration_ms: int | None = None
    model_name: str | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    cost_usd_micros: int | None = None
    outcome: str | None = None
    assessment: str | None = None
    investigation_version: int | None = None
    supervisor_decision: a01.SupervisorDecision | None = None
    recorded_control: str | None = None
    decision_digest: str | None = None
    elapsed_ns: int | None = None


class Activity(BaseModel):
    claim_id: ClaimID
    investigation_id: UUID
    run_id: UUID
    historical: Literal[True] = True
    unfinished_steps: list[str]
    events: list[Event]


class Document(BaseModel):
    document_id: str
    document_type: str
    title: str
    received_date: str
    verification_required: bool
    sha256: str


class RuleView(BaseModel):
    id: str
    name: str
    condition: str
    action: str
    version: str


class Evidence(Bound):
    claim_id: ClaimID
    original: Original
    authorizations: list[structured.Authorization]
    applicability: tuple[AuthorizationCandidate, ...]
    documents: list[Document]
    rules: list[RuleView]
    policy_id: str | None
    validation_status: str | None
    validation_reason: str | None
    checks: tuple[Check, ...] | None
    restrictions: tuple[str, ...]
    references: list[EvidenceReference]
    gaps: tuple[str, ...]
    conflicts: tuple[str, ...]
    pending_documents: tuple[str, ...]


def _claim(key):
    a05_runtime._pins()
    found = claims.get_claim(key)
    if found.status == "not_found":
        raise Conflict("unknown_case", "Claim not found.", 404)
    if not found.claim or found.claim.claim_id != key:
        raise Conflict("source", "Claim information is unavailable.", 503)
    return found.claim


def _original(claim):
    result = structured.get_remittance(claim.claim_id)
    if result.status != "ok" or len(result.matches) != 1:
        raise Conflict("source", "Payment information is unavailable.", 503)
    remittance = result.matches[0].record
    if remittance.claim_id != claim.claim_id or remittance.payer_id != claim.payer_id:
        raise Conflict()
    patients = structured.get_patient(claim.member_id)
    visits = structured.get_encounter(claim.encounter_id)
    if len(patients.matches) != 1 or len(visits.matches) != 1:
        raise Conflict("source", "Patient or visit information is unavailable.", 503)
    patient, encounter = patients.matches[0].record, visits.matches[0].record
    ops.require(patient.member_id == claim.member_id and patient.payer_id == claim.payer_id
                and encounter.patient_id == patient.patient_id and encounter.encounter_id == claim.encounter_id
                and encounter.service_date == claim.service_date and encounter.procedure_code == claim.procedure_code
                and encounter.facility_id == claim.facility_id)
    return Original(patient=patient, encounter=encounter, claim=claim, remittance=remittance)


def _find(key, iid=None):
    if iid:
        try:
            meta = states.get_investigation(iid)
        except states.NotFound:
            meta = None
        if not meta or meta.claim_id != key:
            raise Conflict("not_found", "No matching investigation for this claim.", 404)
        return meta
    with states._transaction() as db:
        rows = db.execute("SELECT investigation_id FROM investigations WHERE claim_id=? AND active=1",
                          (key,)).fetchall()
        if len(rows) > 1:
            raise Conflict()
        return states._get(db, rows[0][0]) if rows else None


_NEXT = {
    "not_started": "Start an eligibility check and investigation.",
    "suppressed": "No investigation required under the eligibility rules.",
    "inspection_only": "Investigation already exists. Inspect its current status.",
    "held": "Work is incomplete or cannot be verified. Inspect activity and seek human review.",
    "await_approval": "Review the evidence and proposed simulated change. Approve or reject separately.",
    "verify_document": "Human verification against the original document is required. Keep this case on hold.",
    "clarify": "Review the conflicting evidence and request clarification.",
    "decision_recorded": "Resume separately to apply the recorded decision after revalidation.",
    "rejected": "Rejected. No correction prepared.",
    "clarification_held": "Clarification recorded. The evidence hold remains.",
    "simulated_only": "Simulated copy prepared. No submission or financial action.",
}


def _simulation(claim, saved):
    row = saved["outcome"]
    change = saved["assessment"].result.correction
    original = asdict(claim)
    ops.require(row["original_sha256"] == ops.digest(original)
                and change.claim_id == claim.claim_id and change.original_value == claim.authorization_reference
                and row["difference"] == change.model_dump(mode="json")
                and ops.digest(row["simulated"]) == ops.digest(original | {"authorization_reference": change.proposed_value})
                and row["simulation_only"] is True, "unverified simulation")
    return Simulation(simulated_claim=row["simulated"], difference=row["difference"],
                      decision_id=row["decision"], result_id=row["result"], original_sha256=row["original_sha256"])


def _case(claim, meta, status=None):
    original = _original(claim)
    rem = original.remittance
    data = dict(session_id=_session(), original=original,
                patient_name=f"{original.patient.first_name} {original.patient.last_name}",
                payer_id=claim.payer_id, procedure_code=claim.procedure_code,
                procedure_description=original.encounter.procedure_description,
                claim_id=claim.claim_id, claim_status=claim.claim_status, service_date=claim.service_date,
                billed_amount_cents=claim.billed_amount_cents, expected_payment_cents=claim.expected_payment_cents,
                outstanding_cents=max(0, claim.expected_payment_cents-rem.paid_amount_cents),
                adjudication_status=rem.adjudication_status, paid_amount_cents=rem.paid_amount_cents,
                investigation_id=meta.investigation_id if meta else None, run_id=meta.run_id if meta else None)
    if not meta and rem.adjudication_status == "PAID":
        status = "suppressed"
    if meta and status is None:
        saved = workflow.recover(meta.investigation_id)
        status = saved["status"]
        if status != "held":
            req, record = saved["request"], saved["decision"]
            auth = saved["authorization"]
            if status == "awaiting_review":
                status = ("await_approval" if saved["assessment"] else
                          "verify_document" if auth.pending_documents else "clarify")
            data.update(investigation_version=req.investigation_version, evidence_version=req.evidence_version,
                        potential_exposure_cents=saved["state"].potential_exposure_cents,
                        decision_id=record.decision.decision_id if record else None,
                        decision=record.decision.decision if record else None)
            data.update(request_id=req.request_id, review_type=req.review_type, review_event_id=req.trace_event_id,
                        recommendation_version=req.recommendation_version,
                        target=saved["target"] if status == "await_approval" else None,
                        claim_finding=saved["claim"].summary, authorization_outcome=auth.authorization_outcome,
                        authorization_finding=auth.summary, pending_documents=auth.pending_documents,
                        gaps=saved["state"].gaps, conflicts=saved["state"].conflicts,
                        decision_time=record.decision.timestamp if record else None,
                        reviewer=record.decision.reviewer_id if record else None)
            if saved["assessment"]:
                data.update(result_id=saved["assessment"].result.result_id)
            if saved["assessment"] and status in ("await_approval", "simulated_only"):
                data.update(correction=saved["assessment"].result.correction,
                            recommendation=saved["assessment"].result.summary)
            if status == "simulated_only":
                data.update(simulation=_simulation(claim, saved))
    status = status or "not_started"
    actions = {"not_started": ["investigate"], "await_approval": ["approve", "reject"],
               "decision_recorded": ["resume"], "inspection_only": ["inspect"]}
    if status in ("clarify", "verify_document"):
        actions[status] = ["clarify", "request_evidence", "escalate"]
    return Case(**data, status=status, next_step=_NEXT[status], allowed_actions=actions.get(status, []))


@app.get("/cases")
def cases() -> list[Candidate]:
    """Include approved synthetic claims with or without an active investigation."""
    a05_runtime._pins()
    with sources._connection() as db:
        keys = [r[0] for r in db.execute("SELECT claim_id FROM claims ORDER BY claim_id")]
    return [Candidate(**_case(_claim(key), _find(key)).model_dump()) for key in keys]


@app.get("/cases/{id}")
def detail(id: ClaimID, investigation_id: UUID4 | None = None) -> Case:
    return _case(_claim(id), _find(id, investigation_id))


@app.post("/cases/{id}/investigate", dependencies=[Depends(_bind_session)])
async def investigate(id: ClaimID, request: Request) -> Case:
    """No request body. Duplicate starts return an inspection link only."""
    if await request.body():
        raise Conflict("invalid_request", "Start with the claim number only.", 422)
    return await run_in_threadpool(_investigate, id)


def _investigate(id):
    claim = _claim(id)
    result = workflow.investigate(id)
    if result["status"] == "suppressed":
        return _case(claim, None, "suppressed")
    meta = _find(id, UUID(result["investigation_id"]))
    return _case(claim, meta, "inspection_only" if result["status"] == "inspection_only" else None)


def _decision(db, meta, version, pair, info):
    """The recorded proposal is not a claim that its target actually ran."""
    first, last = pair
    folder = workflow._root() / str(first.attempt_id)
    try:
        source = folder / str(UUID(first.input_ref))
        result = folder / str(UUID(last.output_ref))
        checksum = folder / "output.sha256"
        if not all(p.resolve(strict=True) == p and p.stat().st_nlink == 1 for p in (source, result, checksum)):
            return None
        raw = source.read_bytes()
        case = ops.SupervisorCase.model_validate_json(raw)
        output = result.read_bytes()
        if (first.status != "running" or first.invocation_id != last.invocation_id
                or sha256(raw).hexdigest() != info["binding"] or case.run_id != meta.run_id
                or case.state != states._state(db, meta, version)
                or sha256(output).hexdigest() != checksum.read_text(encoding="ascii")
                or json.loads(output) != info["decision"]):
            return None
        return a01.SupervisorDecision.model_validate_json(output)
    except (OSError, ValueError, TypeError):
        return None


@app.get("/cases/{id}/activity")
def activity(id: ClaimID, investigation_id: UUID4) -> Activity:
    """Saved activity only. Unmatched starts may be running or interrupted."""
    _claim(id)
    events = []
    started, ended = set(), set()
    with states._transaction(operation="activity") as db:
        try:
            meta = states._get(db, states._key(investigation_id))
        except states.NotFound:
            meta = None
        if not meta or meta.claim_id != id:
            raise Conflict("not_found", "No matching investigation for this claim.", 404)
        for seq, e in enumerate(trace_store._timeline(db, investigation_id, meta.run_id), 1):
            ops.require(e.investigation_id == investigation_id and e.run_id == meta.run_id)
            events.append(Event(step=e.tool_name or e.kind, agent=e.agent_id, trace_sequence=seq,
                                reference=str(e.event_id), **e.model_dump()))
        rows = db.execute("SELECT * FROM workflow_events WHERE investigation_id=?", (str(investigation_id),))
        for row in rows:
            if ops.digest(row[:-1]) != row[-1]:
                raise Conflict()
            _, step, phase, version, utc, elapsed, payload, _ = row
            (started if phase == "start" else ended).add(step)
            info = json.loads(payload)
            event = Event(timestamp=utc, step=step, kind="workflow", status=phase,
                          investigation_version=version, elapsed_ns=None if phase == "start" else elapsed,
                          reference=f"{step}/{version}/{phase}")
            if phase == "failed":
                event.error_code = info["error"]
            if phase == "done" and step in ("review", "mock"):
                event.recorded_control = info.get("supervisor")
                event.decision_digest = info.get("decision_digest")
            if phase == "done" and step.startswith("decision/"):
                event.attempt_id = UUID(info["attempt"])
                pair = [e for e in events if e.agent == "A01" and e.attempt_id == event.attempt_id]
                if len(pair) == 2 and pair[-1].status == "succeeded":
                    event.supervisor_decision = _decision(db, meta, version, pair, info)
            events.append(event)
    return Activity(claim_id=id, investigation_id=investigation_id, run_id=meta.run_id,
                    unfinished_steps=sorted(started-ended),
                    events=sorted(events, key=lambda e: e.timestamp))


def _verified(id, iid):
    _claim(id)
    meta = _find(id, iid)
    saved = workflow.recover(iid)
    if saved["status"] == "held":
        raise Conflict("held", _NEXT["held"])
    return meta, saved


def _documents(claim, saved):
    state = saved["state"]
    linked = {r.source_id for r in state.evidence if r.table == "document_index" or r.kind == "page"}
    pending = set(saved["authorization"].pending_documents)
    policy = saved["assessment"].package.policy.original if saved["assessment"] else None
    eligible = pending | ({policy.source_id} if policy else set())
    ops.require(eligible <= linked)
    with sources._connection() as db:
        for key in sorted(eligible):
            row = db.execute("SELECT * FROM document_index WHERE document_id=?", (key,)).fetchone()
            path = f"unstructured/{key}.pdf"
            pin = dict(a05_runtime._PINS).get(path)
            ops.require(row and pin and row["file_path"] == path and row["payer_id"] == claim.payer_id)
            if key in pending:
                ops.require(row["member_id"] == claim.member_id and row["document_type"] == "PAYER_CORRESPONDENCE")
            else:
                ops.require(row["member_id"] is None and row["document_type"] == "PAYER_POLICY"
                            and policy.kind == "page" and policy.origin == "source")
            yield Document(document_id=key, document_type=row["document_type"], title=row["document_title"],
                           received_date=row["received_date"], verification_required=key in pending, sha256=pin)


@app.get("/cases/{id}/documents/{document_id}", response_class=Response,
         responses={200: {"content": {"application/pdf": {"schema": {"type": "string", "format": "binary"}}}}})
def document(id: ClaimID, document_id: Annotated[str, Field(pattern=r"^DOC-[0-9]{3}$")],
             investigation_id: UUID4) -> Response:
    """View linked original bytes only. Viewing does not verify evidence."""
    _, saved = _verified(id, investigation_id)
    for doc in _documents(_claim(id), saved):
        if doc.document_id == document_id:
            raw = sources.resolve_source(f"unstructured/{doc.document_id}.pdf").read_bytes()
            if sha256(raw).hexdigest() != doc.sha256:
                raise Conflict("integrity", "Original document could not be verified.", 503)
            return Response(raw, media_type="application/pdf", headers={
                "Content-Disposition": f'inline; filename="{doc.document_id}.pdf"',
                "X-Content-Type-Options": "nosniff"})
    raise Conflict("not_found", "No linked document for this investigation.", 404)


@app.get("/cases/{id}/evidence")
def evidence(id: ClaimID, investigation_id: UUID4) -> Evidence:
    _, saved = _verified(id, investigation_id)
    state, auth = saved["state"], saved["authorization"]
    claim = _claim(id)
    refs = list(dict.fromkeys((*state.evidence, *saved["request"].rule_refs)))
    if not state.evidence:
        raise Conflict("missing_evidence", "Evidence unavailable. Inspect activity.", 409)
    records = structured.get_authorization(claim.member_id, claim.payer_id)
    keys = {c.source.source_id for c in auth.candidates}
    rows = [m.record for m in records.matches if m.record.auth_record_id in keys]
    ops.require({r.auth_record_id for r in rows} == keys)
    policy = saved["assessment"].package.policy if saved["assessment"] else None
    rule_ids = {ref.source_id for ref in refs if ref.kind == "rule"}
    if policy:
        rule_ids.update(r.id for r in policy.rules)
    applicable = [RuleView(**asdict(r)) for r in rules.get_payer_rules().rules if r.id in rule_ids]
    ops.require({r.id for r in applicable} == rule_ids)
    return Evidence(claim_id=id, investigation_id=investigation_id, original=_original(claim),
                    investigation_version=state.investigation_version, evidence_version=state.evidence_version,
                    references=refs, gaps=state.gaps, conflicts=state.conflicts,
                    authorizations=rows, applicability=auth.candidates, pending_documents=auth.pending_documents,
                    documents=list(_documents(claim, saved)), rules=applicable,
                    policy_id=policy.policy_id if policy else None, checks=policy.checks if policy else None,
                    validation_reason=policy.reason if policy else None,
                    validation_status=policy.validation_status if policy else None,
                    restrictions=saved["assessment"].result.limitations if policy else
                    (("Human verification against the original is required.",) if auth.pending_documents
                     else ("Unresolved evidence requires clarification.",)))


def _current(id, body):
    meta, saved = _verified(id, body.investigation_id)
    req = saved["request"]
    if (body.investigation_version, body.evidence_version) != (req.investigation_version, req.evidence_version):
        raise Conflict("stale", "Case or evidence changed. Reload before continuing.")
    return meta, saved


@app.post("/cases/{id}/review", dependencies=[Depends(_bind_session)])
def review(id: ClaimID, body: Review) -> Case:
    """Record the local analyst's decision. This never resumes execution."""
    with _decision_lock:
        return _review(id, body)


def _review(id, body):
    meta, saved = _current(id, body)
    req = saved["request"]
    if saved["status"] != "awaiting_review":
        raise Conflict()
    if (body.request_id, body.target, body.recommendation_version) != (
            req.request_id, saved["target"], req.recommendation_version):
        raise Conflict("stale", "Review target changed. Reload the current case.")
    if req.review_type == "recovery_approval":
        if body.decision not in ("approve", "reject"):
            raise Conflict()
    elif body.decision in ("approve", "reject"):
        raise Conflict()
    if body.decision in ("approve", "clarify") and not body.evidence_reviewed:
        raise Conflict("evidence_required", "Review the original evidence before confirming.")
    decision = HumanReviewDecision(investigation_id=body.investigation_id,
        investigation_version=body.investigation_version, evidence_version=body.evidence_version,
        recommendation_version=body.recommendation_version, request_id=req.request_id,
        reviewer_id="local-analyst", timestamp=datetime.now(UTC), review_type=req.review_type,
        reason=body.reason, decision=body.decision, evidence=saved["state"].evidence if body.evidence_reviewed else ())
    workflow.review(decision, reviewer_role="analyst", target=body.target)
    return _case(_claim(id), meta)


@app.post("/cases/{id}/resume", dependencies=[Depends(_bind_session)])
def resume(id: ClaimID, body: Resume) -> Case:
    """Apply a current decision once. No real submission is possible."""
    with _decision_lock:
        meta, saved = _current(id, body)
        if saved["status"] != "decision_recorded" or saved["decision"].decision.decision_id != body.decision_id:
            raise Conflict()
        workflow.resume(body.investigation_id, body.investigation_version, body.decision_id)
        return _case(_claim(id), meta)


if __name__ == "__main__":
    _store(initialize=True)
    print("Synthetic demo store initialized.")
