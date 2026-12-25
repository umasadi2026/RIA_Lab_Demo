"""Append-only human review records. Nothing in this module executes an action."""
import sqlite3
from typing import Literal
from uuid import UUID, uuid4

from pydantic import Field, UUID4, ValidationError

from . import investigations as runtime
from .contracts import EvidenceReference, HumanFeedback, HumanReviewDecision
from .contracts.common import ClaimID, Contract, Key, Snapshot, Text
from .tools.rules import get_payer_rules
from .tools.validation import ReviewedEvidence, validate_recovery_option

ReviewType = Literal["evidence_clarification", "recovery_approval"]
FeedbackType = Literal["correction", "disagreement"]


class ReviewError(ValueError):
    """Invalid target, duplicate identity or unsupported decision."""


class StaleReview(ReviewError):
    """The request no longer describes the current target."""


class ReviewRequest(Snapshot):
    request_id: UUID4 = Field(default_factory=uuid4)
    claim_id: ClaimID
    run_id: UUID4
    review_type: ReviewType
    proposed_action: Literal["mock_corrected_claim"] | None
    rule_refs: tuple[EvidenceReference, ...]
    trace_event_id: UUID4 | None = None


class DecisionRecord(Contract):
    request: ReviewRequest
    decision: HumanReviewDecision
    reviewer_role: Key


class FeedbackRecord(Contract):
    feedback: HumanFeedback
    feedback_type: FeedbackType
    reviewer_role: Key
    reason: Text


_TABLES = ("review_requests", "review_decisions", "feedback_candidates")
_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS review_requests (
        seq INTEGER PRIMARY KEY, request_id TEXT UNIQUE NOT NULL,
        investigation_id TEXT NOT NULL, version INTEGER NOT NULL,
        review_type TEXT NOT NULL, payload TEXT NOT NULL,
        FOREIGN KEY(investigation_id, version) REFERENCES snapshots(investigation_id, version)
    ) STRICT""",
    """CREATE TABLE IF NOT EXISTS review_decisions (
        seq INTEGER PRIMARY KEY, decision_id TEXT UNIQUE NOT NULL,
        request_id TEXT UNIQUE NOT NULL REFERENCES review_requests(request_id),
        supersedes_id TEXT UNIQUE REFERENCES review_decisions(decision_id),
        reviewer_role TEXT NOT NULL, payload TEXT NOT NULL
    ) STRICT""",
    """CREATE TABLE IF NOT EXISTS feedback_candidates (
        seq INTEGER PRIMARY KEY, feedback_id TEXT UNIQUE NOT NULL,
        decision_id TEXT NOT NULL REFERENCES review_decisions(decision_id),
        payload TEXT NOT NULL
    ) STRICT""",
)


def initialize() -> None:
    with runtime._transaction(write=True) as db:
        for statement in _SCHEMA:
            db.execute(statement)
        for table in _TABLES:
            for operation in ("UPDATE", "DELETE"):
                db.execute(f"""CREATE TRIGGER IF NOT EXISTS protect_{table}_{operation}
                    BEFORE {operation} ON {table}
                    BEGIN SELECT RAISE(ABORT, 'immutable review history'); END""")


def _insert(db, statement, values):
    try:
        db.execute(statement, values)
    except sqlite3.IntegrityError as exc:
        if exc.sqlite_errorname in ("SQLITE_CONSTRAINT_UNIQUE", "SQLITE_CONSTRAINT_PRIMARYKEY"):
            raise ReviewError("Duplicate identity or already answered request") from exc
        raise


def _rules(kind):
    result = get_payer_rules()
    ids = (4, 5, 6, 8) if kind == "evidence_clarification" else range(1, 10)
    expected = {f"BR{i:02}" for i in ids}
    if result.status != "ok" or not expected.issubset({r.id for r in result.rules}):
        raise runtime.StorageError("Required rule versions unavailable")
    return tuple(EvidenceReference(kind="rule", source_id=r.id, source_version=r.version)
                 for r in result.rules if r.id in expected)


def _versions(record):
    return (record.investigation_id, record.investigation_version,
            record.evidence_version, record.recommendation_version)


def _target(db, request):
    key = runtime._key(request.investigation_id)
    meta = runtime._get(db, key)
    if meta.claim_id != request.claim_id or meta.run_id != request.run_id:
        raise ReviewError("Claim or run mismatch")
    state = runtime._snapshot(db, meta, meta.current_version)
    if _versions(state) != _versions(request) or request.rule_refs != _rules(request.review_type):
        raise StaleReview("Investigation, evidence, recommendation or rule version changed")
    if request.review_type == "recovery_approval":
        if request.proposed_action is None or request.recommendation_version is None:
            raise ReviewError("Missing versioned mock correction target")
    elif request.proposed_action is not None:
        raise ReviewError("Clarification cannot target an action")
    if any(e.table == "claims" and e.source_id != meta.claim_id for e in state.evidence):
        raise ReviewError("Foreign claim evidence")
    return state


def create_request(investigation_id: UUID, *, expected_version: int, review_type: ReviewType,
                   proposed_action: str | None = None, trace_event_id: UUID | None = None
                   ) -> ReviewRequest:
    """Capture the exact current target, retaining the immutable WP04B snapshot by FK."""
    key = runtime._key(investigation_id)
    with runtime._transaction(write=True) as db:
        meta = runtime._get(db, key)
        if runtime._positive(expected_version) != meta.current_version:
            raise StaleReview("Reload the investigation")
        state = runtime._snapshot(db, meta, expected_version)
        request = ReviewRequest(
            investigation_id=investigation_id, investigation_version=expected_version,
            claim_id=meta.claim_id, run_id=meta.run_id, evidence_version=state.evidence_version,
            recommendation_version=state.recommendation_version, proposed_action=proposed_action,
            review_type=review_type, rule_refs=_rules(review_type), trace_event_id=trace_event_id,
        )
        _target(db, request)
        if trace_event_id and not db.execute(
            "SELECT 1 FROM trace_events WHERE event_id=? AND investigation_id=? AND run_id=?",
            (str(trace_event_id), key, str(meta.run_id)),
        ).fetchone():
            raise ReviewError("Unknown or foreign trace event")
        _insert(db, """INSERT INTO review_requests
                    (request_id, investigation_id, version, review_type, payload)
                    VALUES (?, ?, ?, ?, ?)""",
                (str(request.request_id), key, expected_version, review_type, request.model_dump_json()))
        return request


def _decode(model, payload):
    try:
        return model.model_validate_json(payload)
    except ValidationError as exc:
        raise runtime.StorageError("Invalid stored review data") from exc


def _request(db, request_id):
    row = db.execute("SELECT payload FROM review_requests WHERE request_id=?",
                     (runtime._key(request_id),)).fetchone()
    if not row:
        raise runtime.NotFound("Review request not found")
    return _decode(ReviewRequest, row[0])


def get_request(request_id: UUID) -> ReviewRequest:
    with runtime._transaction() as db:
        return _request(db, request_id)


def _latest(db, request):
    return db.execute("""SELECT request_id FROM review_requests
                        WHERE investigation_id=? ORDER BY seq DESC LIMIT 1""",
                      (str(request.investigation_id),)).fetchone()[0] == str(request.request_id)


def _check_evidence(state, refs):
    if any(ref not in state.evidence for ref in refs):
        raise ReviewError("Evidence outside the reviewed snapshot")


def _check_approval(state, decision, request, reviewed):
    if state.evidence_status != "complete" or set(decision.evidence) != set(state.evidence):
        raise ReviewError("Approval requires complete, fully cited evidence")
    for item in reviewed:
        if not isinstance(item, ReviewedEvidence) or not any(
            ref.kind == "page" and ref.source_id == item.document_id
            and ref.page_number == item.page_number for ref in decision.evidence
        ):
            raise ReviewError("Unbound reviewed page")
    result = validate_recovery_option(request.claim_id, request.proposed_action, reviewed)
    if result.status != "supported":
        raise ReviewError("Deterministic validation did not support this action")


def record_decision(decision: HumanReviewDecision, *, reviewer_role: str,
                    reviewed: tuple[ReviewedEvidence, ...] = ()) -> DecisionRecord:
    if type(decision) is not HumanReviewDecision or type(reviewed) is not tuple:
        raise ReviewError("Invalid decision or transcription collection")
    decision = HumanReviewDecision.model_validate(decision.model_dump(warnings=False))
    with runtime._transaction(write=True) as db:
        req = _request(db, decision.request_id)
        record = DecisionRecord(request=req, decision=decision, reviewer_role=reviewer_role)
        state = _target(db, req)
        if not _latest(db, req):
            raise StaleReview("A newer review request exists")
        if _versions(decision) != _versions(req) or decision.review_type != req.review_type:
            raise ReviewError("Decision does not match request")
        _check_evidence(state, decision.evidence)
        previous = db.execute("""SELECT d.decision_id FROM review_decisions d
            JOIN review_requests r USING(request_id)
            WHERE r.investigation_id=? AND r.review_type=? ORDER BY d.seq DESC LIMIT 1""",
            (str(req.investigation_id), req.review_type)).fetchone()
        if decision.supersedes_id != (UUID(previous[0]) if previous else None):
            raise ReviewError("Must reference the prior decision for this review type")
        if decision.decision == "approve":
            _check_approval(state, decision, req, reviewed)
        elif reviewed:
            raise ReviewError("Transcriptions apply only to action validation")
        _insert(db, """INSERT INTO review_decisions
            (decision_id, request_id, supersedes_id, reviewer_role, payload)
            VALUES (?, ?, ?, ?, ?)""",
            (str(decision.decision_id), str(req.request_id),
             str(decision.supersedes_id) if decision.supersedes_id else None,
             reviewer_role, decision.model_dump_json()))
        return record


_JOIN = """SELECT r.payload, d.payload, d.reviewer_role FROM review_decisions d
           JOIN review_requests r USING(request_id) """


def _record(row):
    if row is None:
        raise runtime.NotFound("Review decision not found")
    return DecisionRecord(request=_decode(ReviewRequest, row[0]),
                          decision=_decode(HumanReviewDecision, row[1]), reviewer_role=row[2])


def _decision(db, decision_id):
    return _record(db.execute(_JOIN + "WHERE d.decision_id=?",
                              (runtime._key(decision_id),)).fetchone())


def get_decision(decision_id: UUID) -> DecisionRecord:
    with runtime._transaction() as db:
        return _decision(db, decision_id)


def history(investigation_id: UUID) -> tuple[DecisionRecord, ...]:
    with runtime._transaction() as db:
        key = runtime._key(investigation_id)
        runtime._get(db, key)
        return tuple(_record(row) for row in db.execute(
            _JOIN + "WHERE r.investigation_id=? ORDER BY d.seq", (key,)))


def is_current(decision_id: UUID) -> bool:
    """Freshness only. This never grants permission to take action."""
    with runtime._transaction() as db:
        req = _decision(db, decision_id).request
        try:
            _target(db, req)
        except StaleReview:
            return False
        return _latest(db, req)


def record_feedback(feedback: HumanFeedback, *, feedback_type: FeedbackType,
                    reviewer_role: str, reason: str) -> FeedbackRecord:
    if type(feedback) is not HumanFeedback:
        raise ReviewError("Expected HumanFeedback")
    feedback = HumanFeedback.model_validate(feedback.model_dump(warnings=False))
    record = FeedbackRecord(feedback=feedback, feedback_type=feedback_type,
                            reviewer_role=reviewer_role, reason=reason)
    with runtime._transaction(write=True) as db:
        req = _decision(db, feedback.decision_id).request
        if _versions(feedback) != _versions(req):
            raise ReviewError("Feedback target mismatch")
        meta = runtime._get(db, str(req.investigation_id))
        _check_evidence(runtime._snapshot(db, meta, req.investigation_version), feedback.evidence)
        _insert(db, """INSERT INTO feedback_candidates
                    (feedback_id, decision_id, payload) VALUES (?, ?, ?)""",
                (str(feedback.feedback_id), str(feedback.decision_id), record.model_dump_json()))
    return record


def feedback_history(decision_id: UUID) -> tuple[FeedbackRecord, ...]:
    with runtime._transaction() as db:
        _decision(db, decision_id)
        return tuple(_decode(FeedbackRecord, row[0]) for row in db.execute(
            "SELECT payload FROM feedback_candidates WHERE decision_id=? ORDER BY seq",
            (str(decision_id),)))
