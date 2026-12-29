"""WP12 local synthetic workbench boundary. No operational store or model dispatch."""
from datetime import UTC, datetime
from pathlib import Path
from threading import Lock
from typing import Annotated, Literal
from uuid import UUID

from fastapi import Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi_offline import FastAPIOffline
from pydantic import BaseModel, ConfigDict, Field, StrictBool, UUID4
from starlette.concurrency import run_in_threadpool

from backend import investigations as states, orchestration as ops, reviews, traceability, workflow
from backend.agents import a05_runtime
from backend.contracts import EvidenceReference, HumanReviewDecision
from backend.contracts.a05 import ProposedCorrection
from backend.contracts.common import ClaimID, Text
from backend.tools import claims, sources, structured

_PARENT = Path(__file__).resolve().parents[1] / "runtime"
# Single local server. Keep competing decision requests out of the interval
# between checkpoint inspection, the backend commits and the response read.
# SQLite and the workflow remain the authority even after a restart.
_decision_lock = Lock()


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


def _store(initialize=False):
    if not isinstance(_PARENT, Path) or _PARENT.resolve(strict=True) != _PARENT:
        raise states.StorageError()
    root = _PARENT / "wp12_demo"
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


@app.middleware("http")
async def local_only(request: Request, call_next):
    if (request.url.hostname not in ("localhost", "127.0.0.1", "::1")
            or not request.client or request.client.host not in ("127.0.0.1", "::1")
            or request.headers.get("origin", str(request.base_url).rstrip("/")) != str(request.base_url).rstrip("/")):
        return _error("local_only", "Use the local workbench address.", 403)
    if (request.url.path in ("/docs", "/docs/oauth2-redirect", "/openapi.json")
            or request.url.path.startswith("/static-offline-docs/")):
        return await call_next(request)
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
    claim_id: ClaimID
    claim_status: str
    adjudication_status: str
    paid_amount_cents: int
    service_date: str
    expected_payment_cents: int
    investigation_id: UUID | None


class Case(Candidate):
    status: str
    next_step: str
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


class Activity(BaseModel):
    claim_id: ClaimID
    investigation_id: UUID
    historical: Literal[True] = True
    unfinished_steps: list[str]
    events: list[Event]


class Evidence(Bound):
    claim_id: ClaimID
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


def _candidate(claim, meta):
    result = structured.get_remittance(claim.claim_id)
    if result.status != "ok" or len(result.matches) != 1:
        raise Conflict("source", "Payment information is unavailable.", 503)
    remittance = result.matches[0].record
    if remittance.claim_id != claim.claim_id or remittance.payer_id != claim.payer_id:
        raise Conflict()
    return Candidate(claim_id=claim.claim_id, claim_status=claim.claim_status,
                     adjudication_status=remittance.adjudication_status, paid_amount_cents=remittance.paid_amount_cents,
                     service_date=claim.service_date, expected_payment_cents=claim.expected_payment_cents,
                     investigation_id=meta.investigation_id if meta else None)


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


def _case(claim, meta, status=None):
    data = _candidate(claim, meta).model_dump()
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
            if status in ("await_approval", "verify_document", "clarify"):
                data.update(request_id=req.request_id, review_type=req.review_type, target=saved["target"],
                            recommendation_version=req.recommendation_version)
            if saved["assessment"] and status in ("await_approval", "simulated_only"):
                data.update(correction=saved["assessment"].result.correction)
    status = status or "not_started"
    return Case(**data, status=status, next_step=_NEXT[status])


@app.get("/cases")
def cases() -> list[Candidate]:
    """Include approved synthetic claims with or without an active investigation."""
    a05_runtime._pins()
    with sources._connection() as db:
        keys = [r[0] for r in db.execute("SELECT claim_id FROM claims ORDER BY claim_id")]
    return [_candidate(_claim(key), _find(key)) for key in keys]


@app.get("/cases/{id}")
def detail(id: ClaimID, investigation_id: UUID4 | None = None) -> Case:
    return _case(_claim(id), _find(id, investigation_id))


@app.post("/cases/{id}/investigate")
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


@app.get("/cases/{id}/activity")
def activity(id: ClaimID, investigation_id: UUID4) -> Activity:
    """Saved activity only. An unmatched start may still be running or interrupted."""
    _claim(id)
    meta = _find(id, investigation_id)
    events = [Event(timestamp=e.timestamp, step=e.tool_name or e.kind, agent=e.agent_id,
                    status=e.status, reference=str(e.event_id))
              for e in traceability.timeline(investigation_id, meta.run_id)]
    started, ended = set(), set()
    with states._transaction() as db:
        rows = db.execute("SELECT * FROM workflow_events WHERE investigation_id=?", (str(investigation_id),))
        for row in rows:
            if ops.digest(row[:-1]) != row[-1]:
                raise Conflict()
            _, step, phase, version, utc, *_ = row
            (started if phase == "start" else ended).add(step)
            events.append(Event(timestamp=utc, step=step, status=phase, reference=f"{step}/{version}/{phase}"))
    return Activity(claim_id=id, investigation_id=investigation_id, unfinished_steps=sorted(started-ended),
                    events=sorted(events, key=lambda e: e.timestamp))


def _verified(id, iid):
    _claim(id)
    meta = _find(id, iid)
    saved = workflow.recover(iid)
    if saved["status"] == "held":
        raise Conflict("held", _NEXT["held"])
    return meta, saved


@app.get("/cases/{id}/evidence")
def evidence(id: ClaimID, investigation_id: UUID4) -> Evidence:
    _, saved = _verified(id, investigation_id)
    state = saved["state"]
    refs = list(dict.fromkeys((*state.evidence, *saved["request"].rule_refs)))
    if not state.evidence:
        raise Conflict("missing_evidence", "Evidence unavailable. Inspect activity.", 409)
    return Evidence(claim_id=id, investigation_id=investigation_id,
                    investigation_version=state.investigation_version, evidence_version=state.evidence_version,
                    references=refs, gaps=state.gaps, conflicts=state.conflicts,
                    pending_documents=saved["authorization"].pending_documents)


def _current(id, body):
    meta, saved = _verified(id, body.investigation_id)
    req = saved["request"]
    if (body.investigation_version, body.evidence_version) != (req.investigation_version, req.evidence_version):
        raise Conflict("stale", "Case or evidence changed. Reload before continuing.")
    return meta, saved


@app.post("/cases/{id}/review")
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


@app.post("/cases/{id}/resume")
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
