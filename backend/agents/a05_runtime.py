"""D34 standalone capture. Only an opaque committed ID leaves this boundary."""
import json
import re
from contextlib import contextmanager
from datetime import UTC, datetime
from hashlib import sha256
from time import monotonic_ns
from typing import Literal
from uuid import UUID, uuid4

from pydantic import UUID4, model_validator

from backend import document_reviews, investigations as states
from backend.contracts.a03 import A03Result
from backend.contracts.a05 import A05Result, A05Task
from backend.contracts.common import Contract, Version
from backend.tools.evidence_package import AssemblyResult, EvidencePackage
from backend.tools.sources import resolve_source
from backend.traceability import store as trace
from . import a05


# Approved V1.0 originals only. No evaluation answers or supplemental inputs.
_PINS = (
    ("configuration/business_rules.json", "11e894444e6155dd0e0ee70846c74ab73c3d2f7e5a9a1be33ef0c24b14f3fbb8"),
    ("configuration/minimal_business_context.md", "594a123f8fa805402a16701eeaacf2a16fb1c042c8ca3f8b13509b0db10e33bc"),
    ("configuration/semantic_mappings.json", "3798ef596498842316790e2de91edba9197529d09b9f9db0accfd520d3bc03cf"),
    ("structured/healthcare_sources.db", "82fc639eddcf9f2b8fb05bd747b7f49db20feb178b492708a00d8fe6796a4735"),
    ("unstructured/DOC-001.pdf", "f2eed15cf86bf1874ece60272084b1d294a9dc9e3a61c838b64515d54fcfcb45"),
    ("unstructured/DOC-002.pdf", "8b3766184437c57d367383f30ffe8f4c95ff924b1af88882c0bd547ea96831fc"),
    ("unstructured/DOC-003.pdf", "99f1683316e0829c98b5e0c3604ee593a9986293bfe73e80f0e4a91104b89198"),
    ("unstructured/DOC-004.pdf", "3020e612d4da4d01a216e4a3011c7c64502d15a54b74c83cefe038a888a2d05e"),
    ("unstructured/DOC-005.pdf", "48b102c6f024e52c7597ef0d72872b0a2603fdaff9f8e1634ab89913d1be9f93"),
)


class _RetainedAssessment(Contract):
    format_version: Literal[1] = 1
    baseline: Literal["WP08C.5/V1.0"] = "WP08C.5/V1.0"
    sources: tuple[tuple[str, str], ...] = _PINS
    result: A05Result
    package: EvidencePackage | None
    start_event_id: UUID4
    terminal_event_id: UUID4
    saved_version: Version | None
    saved_evidence_version: Version | None


_SCHEMA = (
    """CREATE TABLE a05_results (
        result_id TEXT PRIMARY KEY,
        investigation_id TEXT NOT NULL,
        input_version INTEGER NOT NULL CHECK(input_version>0),
        invocation_id TEXT NOT NULL UNIQUE,
        attempt_id TEXT NOT NULL UNIQUE,
        start_event_id TEXT NOT NULL UNIQUE REFERENCES trace_events(event_id),
        terminal_event_id TEXT NOT NULL UNIQUE REFERENCES trace_events(event_id) DEFERRABLE INITIALLY DEFERRED,
        saved_version INTEGER CHECK(saved_version=input_version+1),
        payload BLOB NOT NULL,
        digest TEXT NOT NULL CHECK(length(digest)=64),
        UNIQUE(investigation_id,input_version),
        FOREIGN KEY(investigation_id,input_version) REFERENCES snapshots(investigation_id,version),
        FOREIGN KEY(investigation_id,saved_version) REFERENCES snapshots(investigation_id,version)
    ) STRICT, WITHOUT ROWID""",
    """CREATE TRIGGER a05_no_update BEFORE UPDATE ON a05_results
       BEGIN SELECT RAISE(ABORT,'immutable assessment'); END""",
    """CREATE TRIGGER a05_no_delete BEFORE DELETE ON a05_results
       BEGIN SELECT RAISE(ABORT,'immutable assessment'); END""",
    # SQLite REPLACE can bypass DELETE triggers when recursive triggers are off.
    """CREATE TRIGGER a05_no_replace BEFORE INSERT ON a05_results
       WHEN EXISTS(SELECT 1 FROM a05_results WHERE result_id=NEW.result_id
         OR invocation_id=NEW.invocation_id OR attempt_id=NEW.attempt_id
         OR start_event_id=NEW.start_event_id OR terminal_event_id=NEW.terminal_event_id
         OR (investigation_id=NEW.investigation_id AND input_version=NEW.input_version))
       BEGIN SELECT RAISE(ABORT,'duplicate assessment'); END""",
)


class CaptureError(RuntimeError):
    """A safe failure category. Never infer that an uncertain commit can be retried."""


def _check(ok, reason="integrity_failure"):
    if not ok:
        raise CaptureError(reason)


def _schema(db):
    definitions = {row[0] for row in db.execute(
        "SELECT sql FROM sqlite_schema WHERE tbl_name='a05_results' AND sql IS NOT NULL")}
    _check(definitions == set(_SCHEMA), "schema_mismatch")


def initialize() -> None:
    """Explicit additive setup only. Never invoked by run_a05."""
    with states._transaction(write=True) as db:
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
        _check({"snapshots", "trace_events", "review_requests", "investigations"} <= tables,
               "missing_prerequisite")
        if "a05_results" not in tables:
            for statement in _SCHEMA:
                db.execute(statement)
        _schema(db)


def _pins():
    for name, digest in _PINS:
        _check(sha256(resolve_source(name).read_bytes()).hexdigest() == digest, "source_changed")


def _root():
    root = states._evaluation_root.get() or states._RUNTIME
    _check(not root.is_symlink() and not root.is_junction(), "audit_unavailable")
    return root


def _receipts(start, result):
    stamps = []
    for phase in ("start", "end"):
        path = _root() / f"t05-{result.assembly_attempt_id}-{phase}.json"
        _check(path.resolve(strict=True) == path and path.stat().st_nlink == 1)
        raw = path.read_bytes()
        data = json.loads(raw)
        stamp = datetime.fromisoformat(data["timestamp"])
        duration = data["duration_ms"]
        _check(stamp.tzinfo == UTC and stamp >= start.timestamp and type(duration) is int and duration >= 0)
        opening = phase == "start"
        expected = dict(tool="assemble_evidence_package", attempt_id=str(result.assembly_attempt_id),
                        timestamp=stamp.isoformat(), status="running" if opening else result.assembly_status,
                        reason="started" if opening else result.reason, duration_ms=duration,
                        events=[] if opening else [e.model_dump(mode="json") for e in result.events])
        _check(raw == json.dumps(expected).encode(), "receipt_mismatch")
        stamps.append((stamp, duration, sha256(raw).digest()))
    _check(stamps[0][0] <= stamps[1][0] <= datetime.now(UTC) and stamps[0][1] <= stamps[1][1])
    return stamps


def _events(db, meta):
    records = []
    for row in db.execute("""SELECT event_id,run_id,invocation_id,parent_id,task_id,attempt_id,terminal,payload
                             FROM trace_events WHERE investigation_id=? ORDER BY sequence""",
                          (str(meta.investigation_id),)):
        e = trace._decode(row[-1])
        _check(e.investigation_id == meta.investigation_id and e.run_id == meta.run_id
               and row[:-1] == (str(e.event_id), str(e.run_id), str(e.invocation_id),
                                str(e.parent_invocation_id) if e.parent_invocation_id else None,
                                str(e.task_id), str(e.attempt_id), e.status != "running"))
        records.append(e)
    return tuple(records)


def _reviews(db, key):
    _check(not db.execute("SELECT 1 FROM review_requests WHERE investigation_id=?", (key,)).fetchone(),
           "review_activity")
    if not db.execute("SELECT 1 FROM sqlite_schema WHERE name='document_requests'").fetchone():
        return ()
    return tuple(db.execute("""SELECT r.request_id,r.version,r.payload,d.payload FROM document_requests r
                               LEFT JOIN document_decisions d USING(request_id)
                               WHERE r.investigation_id=? ORDER BY r.seq""", (key,)))


def _admit(iid, version, claim, evidence, attempt):
    key = states._key(iid)
    states._positive(version)
    if evidence is not None:
        states._positive(evidence)
    _pins()
    with states._transaction(write=True) as db:
        _schema(db)
        meta = states._get(db, key)
        state = states._snapshot(db, meta, meta.current_version)
        _check(meta.active and states._active(state) and version == meta.current_version
               and (claim is None or type(claim) is str and claim == meta.claim_id)
               and evidence in (None, state.evidence_version) and state.review_status == "none"
               and not (state.checkpoint_id or state.decision_id or state.recommendation_version),
               "stale_binding")
        reviews = _reviews(db, key)
        events = _events(db, meta)
        lineage = tuple((e.task_id, e.agent_id) for e in events
                        if e.kind == "agent" and e.agent_id in ("A02", "A03", "A04")
                        and e.status == "succeeded")
        _check(len(state.task_ids) in (0, 1, 2, 4)
               and len(set(state.task_ids)) == len(state.task_ids)
               and lineage == tuple(zip(state.task_ids, ("A02", "A03", "A04", "A03"))),
               "stale_binding")
        _check(not reviews or len(reviews) == 1 and reviews[0][1] == version - 1 and reviews[0][3]
               and any(e.agent_id == "A03" and e.kind == "agent" and e.status == "running"
                       and e.input_ref == reviews[0][0] and e.task_id == state.task_ids[-1]
                       for e in events), "review_activity")
        _check({e.attempt_id for e in events if e.status == "running"} ==
               {e.attempt_id for e in events if e.status != "running"}, "unfinished_attempt")
        _check(not db.execute("SELECT 1 FROM a05_results WHERE investigation_id=? AND input_version=?",
                              (key, version)).fetchone(), "duplicate_input")
        for e in events:
            if e.kind == "agent" and e.agent_id == "A05" and e.status != "running":
                _check(e.status == "blocked" and db.execute(
                    "SELECT 1 FROM a05_results WHERE terminal_event_id=? AND input_version<?",
                    (str(e.event_id), version)).fetchone(), "reconciliation_required")
        task = A05Task(investigation_id=iid, investigation_version=version, claim_id=meta.claim_id,
                       evidence_version=state.evidence_version, task_id=uuid4(), invocation_id=uuid4())
        _check(not db.execute("SELECT 1 FROM trace_events WHERE task_id=? OR invocation_id=?",
                              (str(task.task_id), str(task.invocation_id))).fetchone(), "duplicate_identity")
        start = trace.Record(investigation_id=iid, run_id=meta.run_id, kind="agent", agent_id="A05",
                             attempt_id=attempt, task_id=task.task_id, invocation_id=task.invocation_id,
                             timestamp=datetime.now(UTC), status="running")
        trace._append(db, start)
        _check(_events(db, meta) == events + (start,))
    return meta, state, task, start, events + (start,), reviews


def _validate(pair, task, start, before, state, reviews, *, recorded=None):
    _check(type(pair) is a05._Assessment and type(pair.result) is A05Result)
    r, p = pair.result, pair.package
    _check(A05Result.model_validate_json(r.model_dump_json()) == r)
    _check((r.investigation_id, r.claim_id, r.run_id, r.task_id, r.invocation_id, r.attempt_id,
            r.parent_invocation_id, r.investigation_version, r.evidence_version) ==
           (task.investigation_id, task.claim_id, start.run_id, task.task_id, task.invocation_id,
            start.attempt_id, None, task.investigation_version, task.evidence_version))
    _check(r.disposition != "invalid_or_stale", "stale_binding")
    _check(r.disposition != "technical_failure", "assessment_failed")
    assembly = AssemblyResult(status=r.assembly_status, reason=r.reason, package=p,
                              attempt_id=r.assembly_attempt_id, events=r.events)
    _check(AssemblyResult.model_validate_json(assembly.model_dump_json()) == assembly)
    if recorded is None:
        a05._verify_links(start, before, assembly)
        events = trace.timeline(start.investigation_id, start.run_id)
    else:
        # Historical verification uses only the bounded slice in the reader's transaction.
        events = recorded
        _peer_links(start, assembly, events[len(before):])
    _check(events[:len(before)] == before and len(events) == len(before) + 2 * len(r.events))
    outcomes = {"complete": "ok", "blocked": "incomplete", "supported": "valid",
                "clarification_required": "incomplete"}
    for link, end in zip(r.events, events[len(before)+1::2]):
        _check(end.event_id == link.terminal and end.status == "succeeded"
               and end.outcome == outcomes.get(link.outcome, link.outcome))
    if reviews:
        _check(r.reason == "reviewed_context_only" and p and p.authorization.persisted
               and str(p.authorization.persisted.review_binding.request_id) == reviews[0][0])
    if p is None:
        _check(r.disposition == "clarification_required" and r.evidence_status == "missing"
               and len(r.events) == 1 and r.events[0].tool == "get_case_evidence"
               and r.events[0].outcome == "blocked" and not r.evidence and not r.gaps and not r.conflicts
               and not r.limitations and not r.policy_id and r.calculation_event_id is None
               and all(v is None for v in (r.billed_cents, r.expected_payment_cents, r.paid_amount_cents,
                                            r.potential_exposure_cents)))
    else:
        _check(type(p) is EvidencePackage and p is assembly.package)
        facts = a05._facts(task, start, state, before, p)
        _check(all(getattr(r, k) == v for k, v in facts.items()))
        if r.disposition == "supported":
            _check(r.reason == "verified" and not reviews and state.evidence_status == "complete"
                   and p.governance.stages[-1].agent_id == "A03"
                   and r.correction == a05._proposal(p))
        else:
            expected = ("ineligible" if r.reason == "wrong_route" else "unsupported"
                        if p.policy.validation_status == "unsupported" else "clarification_required")
            _check(r.disposition == expected and r.reason in p.governance.limitations)
    return events


def _successor(state, r):
    if r.disposition != "supported":
        return None
    _check(not state.gaps and not state.conflicts and r.task_id not in state.task_ids
           and all(ref in r.evidence for ref in state.evidence))
    return states._validate(state.model_copy(update=dict(
        investigation_version=state.investigation_version + 1, evidence_version=state.evidence_version + 1,
        recommendation_version=1, status="blocked", review_status="approval_pending",
        evidence=r.evidence, task_ids=state.task_ids + (r.task_id,))))


def _end(start, since, status, result=None):
    return start.model_copy(update=dict(
        event_id=uuid4(), timestamp=datetime.now(UTC), status=status,
        duration_ms=(monotonic_ns() - since) // 1_000_000,
        error_code=None if result else "invalid_input" if status == "blocked" else "execution_failed",
        evidence=result.evidence if result else (), output_ref=str(result.result_id) if result else None))


@contextmanager
def _saving(state, successor):
    if successor:
        with states._saving_state(state.investigation_id, successor,
                                  expected_version=state.investigation_version) as (db, saved):
            _check(saved == successor)
            yield db
    else:
        with states._transaction(write=True) as db:
            yield db


def _row(detail):
    r = detail.result
    raw = detail.model_dump_json().encode()
    _check(_RetainedAssessment.model_validate_json(raw) == detail)
    return (str(r.result_id), str(r.investigation_id), r.investigation_version,
            str(r.invocation_id), str(r.attempt_id), str(detail.start_event_id),
            str(detail.terminal_event_id), detail.saved_version, raw, sha256(raw).hexdigest())


def _verify(db, meta, state, successor, reviews, events, row):
    _schema(db)
    key = str(meta.investigation_id)
    current = states._get(db, key)
    _check(current.run_id == meta.run_id and current.active and current.claim_id == meta.claim_id
           and current.current_version == (successor or state).investigation_version
           and states._snapshot(db, current, meta.current_version) == state
           and states._snapshot(db, current, current.current_version) == (successor or state)
           and _reviews(db, key) == reviews, "stale_binding")
    _check(_events(db, meta) == events)
    saved = db.execute("SELECT * FROM a05_results WHERE result_id=?", (row[0],)).fetchone()
    _check(saved == row and sha256(saved[-2]).hexdigest() == saved[-1]
           and _row(_RetainedAssessment.model_validate_json(saved[-2])) == saved)


def _commit(context, pair, since):
    meta, state, task, start, before, reviews = context
    events = _validate(pair, task, start, before, state, reviews)
    r = pair.result
    receipts = _receipts(start, r)
    successor = _successor(state, r)
    end = _end(start, since, r.status, r)
    row = _row(_RetainedAssessment(
        result=r, package=pair.package, start_event_id=start.event_id, terminal_event_id=end.event_id,
        saved_version=successor and successor.investigation_version,
        saved_evidence_version=successor and successor.evidence_version))
    redacted = tuple(e.model_copy(update={"excerpt": "[omitted]"}) if e.kind == "page" else e
                     for e in end.evidence)
    expected = events + (end.model_copy(update={"evidence": redacted}),)
    with _saving(state, successor) as db:
        db.execute("INSERT INTO a05_results VALUES (?,?,?,?,?,?,?,?,?,?)", row)
        trace._append(db, end)
        _verify(db, meta, state, successor, reviews, expected, row)
        _pins()
        _check(_receipts(start, r) == receipts)
    # Verify this write only. No retrieval or review interface in D.3B.
    with states._transaction() as db:
        _verify(db, meta, state, successor, reviews, expected, row)
        _pins()
        _check(_receipts(start, r) == receipts)
    return r.result_id


def _failure(attempt, since, start, reason):
    if start:
        try:
            with states._transaction(write=True) as db:
                status = "blocked" if reason in ("stale_binding", "review_activity", "source_changed") else "failed"
                trace._append(db, _end(start, since, status))
            return
        except Exception:
            # The terminal may already exist after an uncertain commit. Never replace it.
            reason = "reconciliation_required"
    try:
        with (_root() / f"a05-{attempt}.json").open("x", encoding="utf-8") as f:
            json.dump(dict(agent="A05", attempt_id=str(attempt), reason=reason,
                           timestamp=datetime.now(UTC).isoformat(),
                           duration_ms=(monotonic_ns() - since) // 1_000_000), f)
    except Exception:
        raise CaptureError("audit_unavailable") from None


def run_a05(investigation_id: UUID, *, expected_version: int, claim_id: str | None = None,
            evidence_version: int | None = None) -> UUID:
    """Persist once. Return a verified write identifier only, never a recommendation."""
    attempt, since, start = uuid4(), monotonic_ns(), None
    try:
        context = _admit(investigation_id, expected_version, claim_id, evidence_version, attempt)
        _, _, task, start, _, _ = context
        pair = a05._assess_with_evidence(task, parent=start)
        return _commit(context, pair, since)
    except Exception as exc:
        if isinstance(exc, CaptureError) and str(exc) in {
                "integrity_failure", "schema_mismatch", "source_changed", "audit_unavailable",
                "receipt_mismatch", "review_activity", "stale_binding", "unfinished_attempt",
                "duplicate_input", "duplicate_identity", "reconciliation_required", "assessment_failed"}:
            reason = str(exc)
        elif isinstance(exc, (states.VersionConflict, states.NotFound)):
            reason = "stale_binding"
        else:
            reason = "execution_failed"
        _failure(attempt, since, start, reason)
    raise CaptureError(reason)


class HistoricalAssessment(Contract):
    purpose: Literal["historical"] = "historical"
    inspection_only: Literal[True] = True
    execution_authorized: Literal[False] = False
    digest: str
    record: _RetainedAssessment


class CitedReviewHandoff(Contract):
    purpose: Literal["current_review"] = "current_review"
    inspection_only: Literal[True] = True
    human_approval_required: Literal[True] = True
    simulation_only: Literal[True] = True
    execution_authorized: Literal[False] = False
    request_id: None = None
    decision_id: None = None
    digest: str
    record: _RetainedAssessment

    @model_validator(mode="after")
    def _supported_only(self):
        r = self.record.result
        if (r.disposition != "supported" or self.record.package is None
                or self.record.saved_version != r.investigation_version + 1
                or self.record.saved_evidence_version != r.evidence_version + 1
                or sha256(self.record.model_dump_json().encode()).hexdigest() != self.digest):
            raise ValueError("Invalid review packet")
        return self


def _redacted(refs):
    return tuple(ref.model_copy(update={"excerpt": "[omitted]"}) if ref.kind == "page" else ref
                 for ref in refs)


def _peer_links(parent, assembly, peers):
    _check(len(peers) == 2 * len(assembly.events))
    for link, start, end in zip(assembly.events, peers[::2], peers[1::2]):
        _check((start.event_id, end.event_id) == (link.start, link.terminal)
               and start.status == "running" and end.status == "succeeded"
               and start.timestamp <= end.timestamp and end.duration_ms is not None
               and not start.evidence and not end.error_code and end.output_ref is None)
        for event in (start, end):
            _check(event.kind == "tool" and event.agent_id == "A05" and event.tool_name == link.tool
                   and event.parent_task_id == event.task_id == parent.task_id
                   and event.parent_invocation_id == parent.invocation_id
                   and event.invocation_id == link.invocation_id and event.attempt_id == link.attempt_id
                   and event.input_ref == (None if link.tool == "get_case_evidence" else str(assembly.attempt_id)))
        if link.tool == "get_case_evidence":
            _check(end.evidence == (_redacted(assembly.package.governance.sources) if assembly.package else ()))
        elif link.tool == "get_claim":
            _check(end.evidence == tuple(x for x in assembly.package.claim.rows if x.table == "claims"))
        elif link.tool == "get_authorization":
            _check(end.evidence == tuple(x.source for x in assembly.package.authorization.records))
        elif link.tool == "validate_recovery_option":
            _check(end.evidence == assembly.package.claim.rows)
        elif link.tool == "get_payer_rules":
            _check([(x.kind, x.source_id, x.source_version) for x in end.evidence] ==
                   [("rule", f"BR{i:02}", "1.0") for i in range(1, 10)])
        elif link.tool == "extract_pdf_text":
            _check(_redacted((assembly.package.policy.original,))[0] in end.evidence)
        elif link.tool == "calculate_exposure":
            _check(not end.evidence)
    if assembly.package:
        refs = assembly.package.governance.sources
        if assembly.package.policy.original:
            refs += (assembly.package.policy.original,)
        _check(assembly.events[-1].tool == "assemble_evidence_package"
               and assembly.events[-1].outcome == assembly.status and peers[-1].evidence == _redacted(refs))


def _history_links(db, meta, state, package, prior):
    # Check the original stage identifiers and snapshots without calling upstream tools.
    opened = {}
    for event in prior:
        if event.status == "running":
            opened[event.attempt_id] = event
        else:
            first = opened.pop(event.attempt_id)
            _check(all(getattr(first, field) == getattr(event, field) for field in (
                "kind", "invocation_id", "agent_id", "task_id", "tool_name",
                "parent_invocation_id", "parent_task_id")))
    _check(not opened)
    if package is None:
        return ()
    key = str(meta.investigation_id)
    stages = package.governance.stages
    _check(len(stages) in (1, 2, 4) and tuple(s.task_id for s in stages) == state.task_ids)
    findings = package.authorization.persisted
    reviews = ()
    for i, stage in enumerate(stages):
        version = state.investigation_version - len(stages) + i + 1
        snapshot = states._snapshot(db, meta, version)
        _check(stage.agent_id == ("A02", "A03", "A04", "A03")[i]
               and stage.input_version == version - 1 and stage.saved_version == version
               and stage.evidence_version == snapshot.evidence_version == state.evidence_version - len(stages) + i + 1
               and snapshot.task_ids == state.task_ids[:i+1]
               and (stage.gaps, stage.conflicts, stage.evidence_status) ==
               (snapshot.gaps, snapshot.conflicts, snapshot.evidence_status))
        opening, terminal = [e for e in prior if e.kind == "agent" and e.task_id == stage.task_id]
        _check(opening.status == "running" and terminal.status == "succeeded"
               and terminal.event_id == stage.terminal_event_id
               and terminal.output_ref == (str(stage.result_id) if stage.result_id else None))
        for event in (opening, terminal):
            _check(event.attempt_id == stage.attempt_id and event.invocation_id == stage.invocation_id
                   and event.agent_id == stage.agent_id
                   and event.parent_invocation_id == (stages[i-1].invocation_id if i else None))
        args = (key, version, str(stage.invocation_id), str(stage.result_id))
        if stage.agent_id == "A03":
            row, = db.execute("""SELECT payload FROM a03_results WHERE investigation_id=? AND version=?
                                 AND invocation_id=? AND result_id=?""", args)
            detail = A03Result.model_validate_json(row[0])
            _check(detail.task_id == stage.task_id and detail.investigation_id == meta.investigation_id
                   and detail.claim_id == meta.claim_id and detail.invocation_id == stage.invocation_id
                   and detail.investigation_version == stage.input_version
                   and detail.parent_invocation_id == terminal.parent_invocation_id
                   and _redacted(detail.evidence) == terminal.evidence
                   and detail.sufficiency == terminal.assessment)
            if stage == stages[-1]:
                _check(findings and all(getattr(detail, name) == getattr(findings, name) for name in (
                    "authorization_outcome", "sufficiency", "suggested_next_step", "correspondence_checked",
                    "pending_documents", "review_binding")))
                candidates = detail.model_dump(mode="json")["candidates"]
                safe = re.sub(r"MEM-[0-9]{4}", "[member omitted]", json.dumps(candidates))
                _check(json.loads(safe) == findings.model_dump(mode="json")["candidates"])
        if stage.agent_id == "A04":
            from .a04_runtime import Execution

            binding = findings.review_binding
            _check(binding and binding.invocation_id == stage.invocation_id
                   and binding.result_id == stage.result_id and binding.evidence_version == stage.evidence_version
                   and package.authorization.coverage == "verified_bound"
                   and package.policy.validation_status == "not_evaluated")
            record = document_reviews._bound_record(db, snapshot, binding.request_id)
            attestation = record.attestation
            _check(attestation.originals_inspected and attestation.accuracy_checked
                   and attestation.completeness_checked and not attestation.gaps)
            row, = db.execute("""SELECT payload FROM a04_results WHERE investigation_id=? AND version=?
                                 AND invocation_id=? AND result_id=?""", args)
            original = Execution.model_validate_json(row[0])
            _check(original.result == record.decision.request.candidate and original.sources == record.sources
                   and record.decision.verification_status == "verified" and original.run_id == meta.run_id)
            reviews = ((str(binding.request_id),),)
    return reviews


def _inspect(db, detail, current):
    r = detail.result
    key = str(r.investigation_id)
    meta = states._get(db, key)
    version = r.investigation_version
    state = states._snapshot(db, meta, version)
    _check(detail.sources == _PINS and meta.current_version >= version and meta.run_id == r.run_id
           and meta.claim_id == r.claim_id and states._active(state)
           and state.review_status == "none" and not (state.recommendation_version or state.decision_id
                                                      or state.checkpoint_id)
           and state.evidence_version == r.evidence_version)
    events = _events(db, meta)
    first, = [i for i, e in enumerate(events) if e.event_id == detail.start_event_id]
    last = first + 1 + 2 * len(r.events)
    start, end = events[first], events[last]
    _check(start.kind == "agent" and start.agent_id == "A05" and start.status == "running"
           and start.parent_invocation_id is None and start.task_id == r.task_id
           and start.invocation_id == r.invocation_id and not start.evidence and not start.input_ref
           and end.event_id == detail.terminal_event_id and end.duration_ms is not None
           and end == start.model_copy(update=dict(
               event_id=detail.terminal_event_id, timestamp=end.timestamp, duration_ms=end.duration_ms,
               status=r.status, output_ref=str(r.result_id), evidence=_redacted(r.evidence)))
           and [e for e in events if e.invocation_id == r.invocation_id] == [start, end])
    receipts = _receipts(start, r)
    _check(start.timestamp <= receipts[0][0] <= events[first+1].timestamp
           and events[last-1].timestamp <= receipts[1][0] <= end.timestamp)
    reviews = _history_links(db, meta, state, detail.package, events[:first])
    task = A05Task(investigation_id=meta.investigation_id, claim_id=meta.claim_id,
                   task_id=start.task_id, invocation_id=start.invocation_id,
                   investigation_version=version, evidence_version=state.evidence_version)
    _validate(a05._Assessment(r, detail.package), task, start, events[:first+1], state, reviews,
              recorded=events[:last])
    successor = _successor(state, r)
    if successor:
        record, = detail.package.authorization.records
        service = detail.package.claim.frozen_source.service_date
        checks = {x.field: x.reason for x in detail.package.policy.checks
                  if x.source == f"authorizations/{record.source.source_id}"}
        _check(record.effective_start.isoformat() <= service <= record.effective_end.isoformat()
               and checks.get("approval") == record.approval_status
               and checks.get("validity") ==
               f"Inclusive check {record.effective_start} <= {service} <= {record.effective_end}")
        _check(detail.saved_version == successor.investigation_version <= meta.current_version
               and detail.saved_evidence_version == successor.evidence_version
               and states._snapshot(db, meta, detail.saved_version) == successor)
    else:
        _check(detail.saved_version is None and detail.saved_evidence_version is None)
    if current:
        _check(successor and meta.active and meta.current_version == detail.saved_version
               and last == len(events) - 1 and not _reviews(db, key), "not_current")
        _pins()
        registry = json.loads(resolve_source("configuration/business_rules.json").read_bytes())
        _check([dict(id=x.id, name=x.name, condition=x.condition, action=x.action)
                for x in detail.package.policy.rules] == registry["rules"])
    _check(_receipts(start, r) == receipts)


def get_assessment(result_id: UUID, *, purpose: Literal["historical", "current_review"],
                   investigation_id: UUID | None = None, claim_id: str | None = None,
                   run_id: UUID | None = None, task_id: UUID | None = None,
                   invocation_id: UUID | None = None, attempt_id: UUID | None = None,
                   terminal_event_id: UUID | None = None, input_version: int | None = None,
                   evidence_version: int | None = None, saved_version: int | None = None,
                   saved_evidence_version: int | None = None) -> HistoricalAssessment | CitedReviewHandoff:
    """Inspect one exact ID. Optional expectations can only narrow the lookup."""
    try:
        _check(type(purpose) is str and purpose in ("historical", "current_review"), "invalid_lookup")
        with states._transaction() as db:
            _schema(db)
            row = db.execute("SELECT * FROM a05_results WHERE result_id=?",
                             (states._key(result_id),)).fetchone()
            _check(row is not None, "unknown_result")
            raw, digest = row[-2:]
            _check(sha256(raw).hexdigest() == digest)
            detail = _RetainedAssessment.model_validate_json(raw)
            _check(_row(detail) == row)
            r = detail.result
            for pin, actual in ((investigation_id, r.investigation_id), (claim_id, r.claim_id),
                                (run_id, r.run_id), (task_id, r.task_id), (invocation_id, r.invocation_id),
                                (attempt_id, r.attempt_id), (terminal_event_id, detail.terminal_event_id),
                                (input_version, r.investigation_version), (evidence_version, r.evidence_version),
                                (saved_version, detail.saved_version),
                                (saved_evidence_version, detail.saved_evidence_version)):
                _check(pin is None or type(pin) is type(actual) and pin == actual, "wrong_binding")
            current = purpose == "current_review"
            _inspect(db, detail, current)
            view = CitedReviewHandoff if current else HistoricalAssessment
            return view(record=detail, digest=digest)
    except CaptureError:
        raise
    except Exception:
        pass
    raise CaptureError("unverifiable_record")
