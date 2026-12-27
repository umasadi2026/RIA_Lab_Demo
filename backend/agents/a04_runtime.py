"""Explicit, offline A04 execution and source-bound review. No routing."""
import json
from datetime import UTC, datetime
from hashlib import sha256
from time import monotonic_ns
from uuid import UUID, uuid4

from pydantic import TypeAdapter, UUID4

from backend import document_reviews as reviews, investigations as states, traceability as trace
from backend.contracts.a03 import A03Task, ReviewBinding
from backend.contracts.a04 import A04Result, A04Task
from backend.contracts.common import Contract, Version
from backend.tools._instrument import _parent
from backend.tools.validation import ReviewedEvidence
from . import a03_runtime
from .a03_binding import bind_review
from .a04 import investigate_documents
from .a04_grounding import _match
from .a04_model import Attempt, Simulation, _observer, _parse
from .a04_openai import OpenAIPilot
from .a04_evaluation import Evaluation

_ATTEMPT = TypeAdapter(Attempt)


class Execution(Contract):
    run_id: UUID4
    upstream_id: UUID4
    result: A04Result
    sources: tuple[reviews.SourceBinding, ...]
    saved_version: Version | None
    attempts: tuple[Attempt, ...]


class ClarificationRequired(ValueError):
    """Evidence cannot safely cross the existing transcription boundary."""


def initialize():
    reviews.initialize()
    with states._transaction(write=True) as db:
        db.execute("""CREATE TABLE IF NOT EXISTS a04_results (
            invocation_id TEXT PRIMARY KEY, result_id TEXT UNIQUE NOT NULL,
            investigation_id TEXT NOT NULL REFERENCES investigations(investigation_id),
            version INTEGER, payload TEXT NOT NULL, UNIQUE(investigation_id,version),
            FOREIGN KEY(investigation_id,version) REFERENCES snapshots(investigation_id,version)
        ) STRICT""")
        db.execute("""CREATE TABLE IF NOT EXISTS a04_attempts (
            seq INTEGER PRIMARY KEY, attempt_id TEXT UNIQUE NOT NULL,
            investigation_id TEXT NOT NULL REFERENCES investigations(investigation_id),
            invocation_id TEXT NOT NULL, payload TEXT NOT NULL
        ) STRICT""")
        for table in ("a04_results", "a04_attempts"):
            for op in ("UPDATE", "DELETE"):
                db.execute(f"""CREATE TRIGGER IF NOT EXISTS protect_{table}_{op}
                    BEFORE {op} ON {table} BEGIN SELECT RAISE(ABORT,'immutable A04'); END""")


def _end(start, since, success, **fields):
    trace.append(start.model_copy(update=dict(
        event_id=uuid4(), status="succeeded" if success else "failed",
        timestamp=datetime.now(UTC), duration_ms=(monotonic_ns() - since) // 1_000_000,
        error_code=None if success else "execution_failed", **fields)))


class _Observer:
    """Separate durable attempt detail survives a later state rollback."""
    prepared = None

    def __init__(self, parent):
        self.parent = parent

    def start(self, request, attempt_id, *, model_name="simulation"):
        self.event = self.parent.model_copy(update=dict(
            event_id=uuid4(), invocation_id=request.request_id, attempt_id=attempt_id,
            parent_task_id=self.parent.task_id, parent_invocation_id=self.parent.invocation_id,
            kind="model", model_name=model_name, input_ref=str(request.request_id),
            timestamp=datetime.now(UTC)))
        trace.append(self.event)
        self.since = monotonic_ns()

    def finish(self, attempt):
        with states._transaction(write=True) as db:
            db.execute("""INSERT INTO a04_attempts(attempt_id,investigation_id,invocation_id,payload)
                          VALUES (?,?,?,?)""", (str(attempt.attempt_id), str(self.parent.investigation_id),
                                               str(self.parent.invocation_id),
                                               _ATTEMPT.dump_json(attempt).decode()))
        _end(self.event, self.since, not attempt.error, output_ref=str(attempt.attempt_id))


def attempts(investigation_id: UUID, invocation_id: UUID) -> tuple[Attempt, ...]:
    """Audit only, including failed and uncommitted runs."""
    with states._transaction() as db:
        rows = db.execute("""SELECT payload FROM a04_attempts WHERE investigation_id=?
                          AND invocation_id=? ORDER BY seq""",
                          (states._key(investigation_id), states._key(invocation_id)))
        return tuple(_ATTEMPT.validate_json(row[0]) for row in rows)


def _upstream(key, version, parent, identifier, historical=False):
    prior = a03_runtime.get_result(key, version=version, invocation_id=parent,
                                   result_id=identifier, historical=historical)
    docs = tuple(e for e in prior.evidence if e.table == "document_index")
    if (prior.suggested_next_step != "A04" or not prior.pending_documents or prior.conflicts
            or {e.source_id for e in docs} != set(prior.pending_documents)):
        raise ValueError("Require A03 outstanding correspondence with full index scope")
    meta = states.get_investigation(key)
    events = trace.timeline(key, meta.run_id, invocation_id=parent)
    if (len(events) != 2 or events[0].agent_id != "A03" or events[0].kind != "agent"
            or events[0].parent_invocation_id != prior.parent_invocation_id):
        raise trace.TraceFailure("Invalid A03 execution lineage")
    return prior, docs


def _active(key, version):
    meta = states.get_investigation(key)
    state = states.get_state(key)
    if states._positive(version) != state.investigation_version:
        raise states.VersionConflict("Reload current investigation")
    if (not meta.active or state.status != "blocked" or state.review_status != "none"
            or state.recommendation_version or state.checkpoint_id or state.decision_id):
        raise ValueError("Expected active blocked investigation without action review")
    events = trace.timeline(key, meta.run_id)
    if {e.attempt_id for e in events if e.status == "running"} != {
            e.attempt_id for e in events if e.status != "running"}:
        raise trace.TraceFailure("Unreconciled attempt")
    if not set(state.task_ids) <= {e.task_id for e in events if e.kind == "agent" and e.status == "succeeded"}:
        raise trace.TraceFailure("Incomplete task history")
    return meta, state


def _verify_children(execution):
    result = execution.result
    children = trace.timeline(result.investigation_id, execution.run_id, children_of=result.invocation_id)
    # A later explicitly requested A03 revalidation has a separate task.
    children = [e for e in children if e.kind != "agent"]
    ends = [e for e in children if e.status != "running"]
    if (len(children) != 2 * len(ends) or any(e.task_id != result.task_id or e.agent_id != "A04"
                                             for e in children)):
        raise trace.TraceFailure("Incomplete nested events")
    tools = [e for e in ends if e.kind == "tool"]
    models = [e for e in ends if e.kind == "model"]
    if (len(tools) != len(execution.sources) or len(models) != len(execution.attempts)
            or len(tools) + len(models) != len(ends)):
        raise trace.TraceFailure("Unexpected A04 children")
    for event, source in zip(tools, execution.sources):
        if (event.tool_name != "extract_pdf_text" or event.status != "succeeded"
                or [(e.source_id, e.page_number) for e in event.evidence] !=
                [(source.document_id, n) for n, _ in source.page_hashes]):
            raise trace.TraceFailure("Missing or inconsistent original extraction")
    parsed = []
    sources = {s.document_id: s for s in execution.sources}
    for event, attempt in zip(models, execution.attempts):
        r = attempt.request
        source = sources.get(r.document_id)
        body = json.loads(r.payload)
        original = body["untrusted_document"]
        hashes = tuple((p["number"], sha256(p["text"].encode()).hexdigest()) for p in original["pages"])
        if (not source or source.page_hashes != hashes or original["document_id"] != r.document_id
                or r.pages != tuple(n for n, _ in hashes)
                or original["source_version"] != "1.0" or body["model"] != r.model
                or body["prompt_version"] != r.prompt_version or r.invocation_id != result.invocation_id
                or event.invocation_id != r.request_id or event.attempt_id != attempt.attempt_id
                or event.status != attempt.status or event.output_ref != str(attempt.attempt_id)):
            raise trace.TraceFailure("Interpretation attempt mismatch")
        if not attempt.error:
            item, error = _parse(attempt.reply.raw, r)
            if error:
                raise trace.TraceFailure("Unparseable successful reply")
            parsed.append(item)
    if (tuple(parsed) != result.interpretations or
            [i.document_id for i in parsed] != list(sources)):
        raise trace.TraceFailure("Missing or unrelated interpretation")


def _insert(db, execution):
    r = execution.result
    db.execute("INSERT INTO a04_results VALUES (?,?,?,?,?)",
               (str(r.invocation_id), str(r.result_id), str(r.investigation_id),
                execution.saved_version, execution.model_dump_json()))


def run_a04(investigation_id: UUID, *, expected_version: int, a03_invocation_id: UUID,
            a03_result_id: UUID, simulation: Simulation | OpenAIPilot | Evaluation) -> Execution:
    if type(simulation) not in (Simulation, OpenAIPilot, Evaluation):
        raise TypeError("Explicit interpretation adapter required")
    meta, state = _active(investigation_id, expected_version)
    prior, docs = _upstream(investigation_id, expected_version, a03_invocation_id, a03_result_id)
    task = A04Task(investigation_id=investigation_id, investigation_version=expected_version,
                   claim_id=state.claim_id, objective="Interpret outstanding correspondence",
                   documents=docs, parent_invocation_id=prior.invocation_id)
    start = trace.Record(investigation_id=investigation_id, run_id=meta.run_id,
                         invocation_id=task.invocation_id, task_id=task.task_id, agent_id="A04",
                         parent_invocation_id=prior.invocation_id, parent_task_id=prior.task_id,
                         input_ref=str(a03_result_id), attempt_id=uuid4(), kind="agent",
                         status="running", timestamp=datetime.now(UTC))
    trace.append(start)
    since = monotonic_ns()
    observer = _Observer(start)
    output = None
    success = False
    try:
        with _parent.set(start), _observer.set(observer):
            raw = investigate_documents(task, simulation=simulation)
        result = A04Result.model_validate(raw.model_dump())
        if result.task != task:
            raise ValueError("A04 correlation mismatch")
        saved = expected_version + 1 if result.status == "succeeded" and not observer.prepared.limitations else None
        run = Execution(run_id=meta.run_id, upstream_id=a03_result_id, result=result,
                        sources=reviews._bindings(observer.prepared, allow_unbound=saved is None), saved_version=saved,
                        attempts=attempts(investigation_id, task.invocation_id))
        if saved is None:
            with states._transaction(write=True) as db:
                _insert(db, run)
        else:
            _verify_children(run)
            conflicts = state.conflicts + result.conflicts
            updated = state.model_copy(update=dict(
                investigation_version=saved, evidence_version=state.evidence_version + 1,
                task_ids=state.task_ids + (task.task_id,), gaps=state.gaps + result.gaps,
                conflicts=conflicts, evidence_status="conflicting" if conflicts else "incomplete",
                evidence=tuple(dict.fromkeys(state.evidence + docs))))
            with states._saving_state(investigation_id, updated, expected_version=expected_version) as (db, _):
                _insert(db, run)
            success = True
        output = str(result.result_id)
        return run
    finally:
        _end(start, since, success, output_ref=output)


def get_execution(investigation_id: UUID, *, version: int, invocation_id: UUID,
                  historical: bool = False) -> Execution:
    meta = states.get_investigation(investigation_id)
    if historical is not True and version != meta.current_version:
        raise states.VersionConflict("Historical A04 reference")
    with states._transaction() as db:
        row = db.execute("""SELECT payload,result_id FROM a04_results WHERE investigation_id=?
                          AND version=? AND invocation_id=?""",
                         (states._key(investigation_id), states._positive(version),
                          states._key(invocation_id))).fetchone()
    if not row:
        raise states.NotFound("Unknown saved A04 execution")
    run = Execution.model_validate_json(row[0])
    r = run.result
    state = states.get_state(investigation_id, version)
    prior, docs = _upstream(investigation_id, version - 1, r.parent_invocation_id,
                            run.upstream_id, historical=True)
    events = trace.timeline(investigation_id, meta.run_id, invocation_id=invocation_id)
    if (run.saved_version != version or run.run_id != meta.run_id or r.status != "succeeded"
            or state.evidence_version != states.get_state(investigation_id, version - 1).evidence_version + 1
            or r.investigation_id != investigation_id or r.invocation_id != invocation_id
            or r.task.investigation_version != version - 1 or r.task.claim_id != state.claim_id
            or r.task.documents != docs or state.task_ids[-2:] != (prior.task_id, r.task_id)
            or tuple(s.document_id for s in run.sources) != tuple(d.source_id for d in docs)
            or len(events) != 2 or events[-1].status != "succeeded" or events[-1].task_id != r.task_id
            or events[0].input_ref != str(run.upstream_id) or events[0].parent_invocation_id != prior.invocation_id
            or events[-1].output_ref != row[1] or row[1] != str(r.result_id)
            or attempts(investigation_id, invocation_id) != run.attempts):
        raise trace.TraceFailure("Incomplete A04 custody")
    _verify_children(run)
    return run


def request_review(investigation_id: UUID, *, version: int, invocation_id: UUID):
    _, state = _active(investigation_id, version)
    run = get_execution(investigation_id, version=version, invocation_id=invocation_id)
    return reviews.create_request(run.result, evidence_version=state.evidence_version)


def _plain_approval(text, fields, original_id):
    """Legacy single-row transcript: optional synthetic label, facts and a corrected old ID only."""
    tokens = text.split()
    if tokens and tokens[0].endswith("Marker") and tokens[0].isalnum():
        tokens = tokens[1:]
    expected = ["APPROVED", *fields[:-1]]
    if original_id and original_id != fields[0]:
        expected.extend(("old", original_id))
    return tokens == expected


def _project(record, prepared, evidence_version):
    review = record.decision
    result = review.request.candidate
    if (review.verification_status != "verified" or result.outcome != "candidate"
            or review.evidence_version != evidence_version or prepared.task != result.task
            or reviews._bindings(prepared) != record.sources):
        raise ClarificationRequired("Current verified findings required")
    changes = {(c.passages[0].page.source_id, c.decision_id): c for c in review.corrections}
    decisions = [d for item in result.interpretations for d in item.decisions]
    restricted = any(d.conditions or d.limitations for d in (*decisions, *review.corrections))
    # An omitted list cannot hide additional source lines. The pre-D28 plain row
    # path requires the entire single line as a reviewed original citation.
    plain = all(len(doc.pages) == 1 and len(doc.pages[0].text.strip().splitlines()) == 1
                and any(ref.source_id == doc.reference.source_id and ref.page_number == 1
                        and ref.excerpt == doc.pages[0].text.strip() for ref in review.reviewed_pages)
                for doc in prepared.context())
    if restricted or not plain:
        # Never fall back to the unrestricted projection on a mapping error.
        try:
            binding = bind_review(record, prepared, evidence_version=evidence_version)
        except ValueError as exc:
            raise ClarificationRequired("Unrepresentable reviewed restrictions") from exc
        if bool(binding.statements) != restricted:
            raise ClarificationRequired("Inconsistent restriction mapping")
    else:
        # Previously supported unrestricted approvals include human corrections.
        reviews._validate(prepared, review, record.attestation)
        binding = ReviewBinding(request_id=review.request_id, result_id=result.result_id,
                                invocation_id=result.invocation_id, evidence_version=evidence_version,
                                mapping_revision="D28-v1", statements=())
    projected = []
    for item, doc in zip(result.interpretations, prepared.context(), strict=True):
        if len(item.decisions) != 1 or item.document_id != doc.reference.source_id:
            raise ClarificationRequired("Require one unambiguous decision per document")
        original = item.decisions[0]
        d = changes.get((item.document_id, original.decision_id), original)
        pages = {p.page.page_number for p in d.passages}
        values = (d.authorization_id, d.member_id, d.payer_id, d.plan_id, d.procedure_code, d.facility_id)
        if (d.intent != "approval" or d.uncertainties
                or len(pages) != 1 or not all(values) or not d.effective_start_date or not d.effective_end_date):
            raise ClarificationRequired("Decision cannot be represented without loss")
        number, = pages
        text = doc.pages[number - 1].text
        fields = (*values, d.effective_start_date.isoformat(), d.effective_end_date.isoformat(), "APPROVED")
        if plain and not restricted and not _plain_approval(text, fields, original.authorization_id):
            raise ClarificationRequired("Unaccounted text in reviewed approval")
        if not all(_match(text, value) for value in fields) or not any(
                "intent" in p.fields and _match(p.page.excerpt, "APPROVED") for p in d.passages):
            raise ClarificationRequired("Single-page literal support required")
        projected.append(ReviewedEvidence(item.document_id, number, *fields))
    if len({tuple(vars(p).values())[2:] for p in projected}) != 1:
        raise ClarificationRequired("Distinct or conflicting decisions need clarification")
    return a03_runtime._Handoff(record, tuple(projected), binding)


def revalidate_a03(investigation_id: UUID, *, expected_version: int, request_id: UUID):
    meta, state = _active(investigation_id, expected_version)
    if state.conflicts:
        raise ClarificationRequired("Unresolved predecessor conflicts")
    record = reviews.current_decision(request_id)
    if not record or record.decision.investigation_id != investigation_id:
        raise ClarificationRequired("Missing or foreign review")
    result = record.decision.request.candidate
    run = get_execution(investigation_id, version=expected_version, invocation_id=result.invocation_id)
    if result != run.result or record.sources != run.sources:
        raise ClarificationRequired("Execution mismatch")
    with states._transaction() as db:
        if reviews._bound_record(db, state, request_id) != record:
            raise reviews.StaleReview("Different persisted review")
    _, prepared = reviews.inspect_request(request_id)
    handoff = _project(record, prepared, state.evidence_version)
    previous, _ = _upstream(investigation_id, expected_version - 1, result.parent_invocation_id,
                            run.upstream_id, historical=True)
    task = A03Task(investigation_id=investigation_id, investigation_version=expected_version,
                   claim_id=state.claim_id, objective="Revalidate verified correspondence",
                   parent_invocation_id=result.invocation_id, reviewed=handoff.rows)
    return a03_runtime._execute(meta, state, task, previous, handoff=handoff)


def get_review_binding(investigation_id: UUID, *, version: int, invocation_id: UUID,
                       result_id: UUID) -> ReviewBinding:
    """Resolve a sufficient direct A03 successor for context only. Never authorize execution."""
    result = a03_runtime.get_result(investigation_id, version=version, invocation_id=invocation_id,
                                    result_id=result_id)
    binding = result.review_binding
    if not binding or result.sufficiency != "sufficient":
        raise ClarificationRequired("No usable reviewed assessment")
    meta = states.get_investigation(investigation_id)
    before = states.get_state(investigation_id, version - 1)
    after = a03_runtime._successor(before, result)
    if (not meta.active or not before.task_ids or before.status != "blocked" or before.review_status != "none"
            or before.conflicts or before.recommendation_version or before.decision_id or before.checkpoint_id
            or binding.evidence_version != before.evidence_version):
        raise reviews.StaleReview("Incompatible predecessor")
    events = trace.timeline(investigation_id, meta.run_id, invocation_id=invocation_id)
    # The trace store deliberately redacts excerpts. Compare its exact safe locators.
    locators = tuple(e.model_copy(update={"excerpt": "[omitted]"}) if e.kind == "page" else e
                     for e in result.evidence)
    if (len(events) != 2 or events[0].status != "running" or events[1].status != "succeeded"
            or events[0].attempt_id != events[1].attempt_id or events[1].evidence != locators
            or any(e.kind != "agent" or e.agent_id != "A03" or e.task_id != result.task_id
                   or e.investigation_id != investigation_id or e.run_id != meta.run_id
                   or e.invocation_id != invocation_id or e.parent_task_id != before.task_ids[-1]
                   or e.parent_invocation_id != binding.invocation_id or e.input_ref != str(binding.request_id)
                   for e in events)):
        raise trace.TraceFailure("Incomplete reviewed assessment trace")
    tools = [e for e in trace.timeline(investigation_id, meta.run_id)
             if e.task_id == result.task_id and e.kind == "tool"]
    starts = {e.attempt_id for e in tools if e.status == "running"}
    ends = {e.attempt_id for e in tools if e.status == "succeeded"}
    if (starts != ends or len(tools) != 2 * len(ends)
            or not any(e.tool_name == "validate_authorization" and e.outcome == "valid" for e in tools)):
        raise trace.TraceFailure("Incomplete validation tool history")
    run = get_execution(investigation_id, version=version - 1, invocation_id=binding.invocation_id,
                        historical=True)
    with states._transaction() as db:
        record = reviews._bound_record(db, before, binding.request_id)
    if run.result != record.decision.request.candidate or run.sources != record.sources:
        raise reviews.StaleReview("Historical execution mismatch")
    handoff = _project(record, reviews.prepare_documents(run.result.task), before.evidence_version)
    handoff.check_result(result)
    with states._transaction() as db:
        current = states._get(db, str(investigation_id))
        if (current != meta or current.current_version != version
                or states._snapshot(db, current, version) != after
                or reviews._bound_record(db, before, binding.request_id) != record):
            raise reviews.StaleReview("No longer the direct reviewed successor")
    return binding
