"""Local source-based review. No authorization, recovery or runtime handoff."""
from hashlib import sha256
from uuid import UUID

from . import investigations as runtime
from .agents.a04_grounding import Preparation, _match, prepare_documents, verify_grounding
from .contracts.a04 import A04Result, DocumentInterpretation, DocumentReviewDecision, DocumentReviewRequest
from .contracts.common import Contract, Text
from .reviews import ReviewError, StaleReview, _decode, _insert
from .tools.sources import resolve_source


class Attestation(Contract):
    originals_inspected: bool
    accuracy_checked: bool
    completeness_checked: bool
    gaps: tuple[Text, ...]
    ambiguity_confirmed: bool = False


class SourceBinding(Contract):
    document_id: str
    logical_path: str
    pdf_sha256: str
    page_hashes: tuple[tuple[int, str], ...]
    extraction: str


class Packet(Contract):
    request: DocumentReviewRequest
    sources: tuple[SourceBinding, ...]


class Record(Contract):
    decision: DocumentReviewDecision
    sources: tuple[SourceBinding, ...]
    attestation: Attestation


def initialize() -> None:
    """Add dedicated tables to an initialized WP04 database."""
    with runtime._transaction(write=True) as db:
        db.execute("""CREATE TABLE IF NOT EXISTS document_requests (
            seq INTEGER PRIMARY KEY, request_id TEXT UNIQUE NOT NULL,
            result_id TEXT UNIQUE NOT NULL, investigation_id TEXT NOT NULL,
            version INTEGER NOT NULL, payload TEXT NOT NULL,
            FOREIGN KEY(investigation_id, version) REFERENCES snapshots(investigation_id, version)
        ) STRICT""")
        db.execute("""CREATE TABLE IF NOT EXISTS document_decisions (
            request_id TEXT PRIMARY KEY REFERENCES document_requests(request_id),
            payload TEXT NOT NULL
        ) STRICT""")
        for table in ("document_requests", "document_decisions"):
            for op in ("UPDATE", "DELETE"):
                db.execute(f"""CREATE TRIGGER IF NOT EXISTS protect_{table}_{op}
                    BEFORE {op} ON {table}
                    BEGIN SELECT RAISE(ABORT, 'immutable document review'); END""")


def _bindings(prepared, *, allow_unbound=False):
    if not allow_unbound and any(not d.digest for d in prepared.documents):
        raise StaleReview("Cannot bind frozen source")
    return tuple(SourceBinding(
        document_id=d.reference.source_id, logical_path=d.path, pdf_sha256=d.digest,
        page_hashes=tuple((p.page_number, sha256(p.text.encode()).hexdigest()) for p in d.pages),
        extraction=d.status) for d in prepared.documents if d.digest)


def _state(db, result, bindings):
    meta = runtime._get(db, runtime._key(result.investigation_id))
    if meta.claim_id != result.task.claim_id:
        raise StaleReview("Investigation changed or unrelated")
    if db.execute("SELECT 1 FROM sqlite_schema WHERE name='a04_results'").fetchone():
        from .agents.a04_runtime import get_execution
        if result.task.investigation_version + 1 != meta.current_version:
            raise StaleReview("Expected saved A04 revision")
        actual = get_execution(meta.investigation_id, version=meta.current_version,
                               invocation_id=result.invocation_id)
        if actual.result != result or actual.sources != bindings:
            raise StaleReview("Not the saved A04 candidate")
    elif meta.current_version != result.task.investigation_version:
        raise StaleReview("Investigation changed or unrelated")
    return runtime._snapshot(db, meta, meta.current_version)


def create_request(candidate: A04Result, *, evidence_version: int) -> Packet:
    candidate = A04Result.model_validate(candidate.model_dump())
    request = DocumentReviewRequest(candidate=candidate, evidence_version=evidence_version)
    packet = Packet(request=request, sources=_bindings(prepare_documents(candidate.task)))
    with runtime._transaction(write=True) as db:
        state = _state(db, candidate, packet.sources)
        if state.evidence_version != evidence_version:
            raise StaleReview("Evidence revision changed")
        _insert(db, """INSERT INTO document_requests
            (request_id,result_id,investigation_id,version,payload) VALUES (?,?,?,?,?)""",
                (str(request.request_id), str(candidate.result_id), str(candidate.investigation_id),
                 state.investigation_version, packet.model_dump_json()))
    return packet


def _current(db, request_id):
    key = runtime._key(request_id)
    row = db.execute("""SELECT payload FROM document_requests
        WHERE request_id=? AND seq=(SELECT max(seq) FROM document_requests
        WHERE investigation_id=(SELECT investigation_id FROM document_requests WHERE request_id=?))""",
                     (key, key)).fetchone()
    if not row:
        raise StaleReview("Unknown or superseded document request")
    packet = _decode(Packet, row[0])
    request = packet.request
    if (request.request_id != request_id or
            _state(db, request.candidate, packet.sources).evidence_version != request.evidence_version):
        raise StaleReview("Request or evidence changed")
    prepared = prepare_documents(request.candidate.task)
    if _bindings(prepared) != packet.sources:
        raise StaleReview("Source or extracted pages changed")
    return packet, prepared


def inspect_request(request_id: UUID) -> tuple[Packet, Preparation]:
    """Retrieve all original extracted pages, including surrounding context."""
    with runtime._transaction() as db:
        return _current(db, request_id)


def original_pdf(request_id: UUID, document_id: str) -> bytes:
    packet, _ = inspect_request(request_id)
    for source in packet.sources:
        if source.document_id == document_id:
            data = resolve_source(source.logical_path).read_bytes()
            if sha256(data).hexdigest().upper() != source.pdf_sha256:
                raise StaleReview("PDF changed")
            return data
    raise ReviewError("Outside request scope")


def _check_grounding(prepared, interpretations):
    report = verify_grounding(prepared, interpretations)
    empty = {f"{i.document_id}:unresolved_interpretation" for i in interpretations
             if i.outcome == "no_findings"}
    if any(c.error or c.unsupported_fields for c in report.checks) or set(report.gaps) - empty:
        raise ReviewError("Unsupported literal or incomplete evidence")


def _corrections(prepared, review):
    originals = {(i.document_id, d.decision_id): d
                 for i in review.request.candidate.interpretations for d in i.decisions}
    for change in review.corrections:
        key = change.passages[0].page.source_id
        old = originals.get((key, change.decision_id))
        if old is None or old.intent != change.intent:
            raise ReviewError("New or changed decisions require a new candidate")
        if change.authorization_id and old.authorization_id != change.authorization_id and any(
                other.authorization_id == change.authorization_id for other in originals.values()):
            raise ReviewError("Potentially conflicting reference requires a new candidate")
        for field, value in old.model_dump(exclude={"passages"}).items():
            if value is not None and value != () and not getattr(change, field):
                raise ReviewError("Cannot remove material fields")
        if not (set(old.conditions) <= set(change.conditions)
                and set(old.limitations) <= set(change.limitations)):
            raise ReviewError("Cannot remove restrictions")
        # Adapt only a temporary copy to the WP07B candidate citation format.
        data = change.model_dump()
        for passage in data["passages"]:
            passage["page"]["origin"] = "model_extracted"
        item = DocumentInterpretation.model_validate(dict(document_id=key, source_version="1.0",
                                                           outcome="findings", decisions=(data,)))
        report = verify_grounding(prepared, (item,))
        if any(c.error or c.unsupported_fields for c in report.checks) or any(
                gap.startswith(key + ":") for gap in report.gaps):
            raise ReviewError("Unsupported correction")


def _validate(prepared, review, attestation):
    result = review.request.candidate
    pages = {(p.document_id, p.page_number): p.text for d in prepared.documents for p in d.pages}
    reviewed = {(p.source_id, p.page_number) for p in review.reviewed_pages}
    for ref in review.reviewed_pages:
        if not _match(pages.get((ref.source_id, ref.page_number), ""), ref.excerpt):
            raise ReviewError("Invalid original citation")
    if not attestation.originals_inspected and reviewed:
        raise ReviewError("Missing original inspection attestation")
    if attestation.completeness_checked and (not pages or reviewed != set(pages) or prepared.limitations):
        raise ReviewError("Incomplete source review")
    if attestation.ambiguity_confirmed and not (attestation.originals_inspected and reviewed
                                               and attestation.accuracy_checked and attestation.gaps):
        raise ReviewError("Document the ambiguity and its original support")
    if review.verification_status != "verified":
        if review.decision == "request_clarification" and not attestation.gaps:
            raise ReviewError("Identify outstanding evidence")
        return
    if not (attestation.originals_inspected and attestation.accuracy_checked
            and attestation.completeness_checked) or attestation.gaps or result.task.gaps:
        raise ReviewError("Full accuracy and completeness review required")
    if not any(i.decisions for i in result.interpretations):
        raise ReviewError("Empty interpretation requires clarification")
    if any(d.intent == "cancellation" and d.effective_start_date is None
           for i in result.interpretations for d in i.decisions):
        raise ReviewError("Unresolved cancellation timing")
    _check_grounding(prepared, result.interpretations)
    _corrections(prepared, review)


def record_decision(decision: DocumentReviewDecision, attestation: Attestation) -> Record:
    decision = DocumentReviewDecision.model_validate(decision.model_dump())
    attestation = Attestation.model_validate(attestation.model_dump())
    with runtime._transaction(write=True) as db:
        packet, prepared = _current(db, decision.request_id)
        if packet.request != decision.request:
            raise ReviewError("Different candidate or request")
        _validate(prepared, decision, attestation)
        record = Record(decision=decision, sources=packet.sources, attestation=attestation)
        _insert(db, "INSERT INTO document_decisions VALUES (?,?)",
                (str(decision.request_id), record.model_dump_json()))
        return record


def current_decision(request_id: UUID) -> Record | None:
    """Only a stored, still-current decision. History alone conveys no authority."""
    with runtime._transaction() as db:
        packet, prepared = _current(db, request_id)
        row = db.execute("SELECT payload FROM document_decisions WHERE request_id=?",
                         (str(request_id),)).fetchone()
        if not row:
            return None
        record = _decode(Record, row[0])
        if record.decision.request != packet.request or record.sources != packet.sources:
            raise StaleReview("Stored decision mismatch")
        _validate(prepared, record.decision, record.attestation)
        return record


def history(investigation_id: UUID) -> tuple[Record, ...]:
    with runtime._transaction() as db:
        rows = db.execute("""SELECT d.payload FROM document_requests r
            JOIN document_decisions d USING(request_id)
            WHERE r.investigation_id=? ORDER BY r.seq""", (runtime._key(investigation_id),))
        return tuple(_decode(Record, row[0]) for row in rows)


def _bound_record(db, state, request_id: UUID) -> Record:
    """Resolve the latest immutable request at the A04 snapshot, never grant fresh authority."""
    key = runtime._key(state.investigation_id)
    row = db.execute("""SELECT r.request_id,r.result_id,r.version,r.payload,d.payload
        FROM document_requests r LEFT JOIN document_decisions d ON d.request_id=r.request_id
        WHERE r.investigation_id=? ORDER BY r.seq DESC LIMIT 1""", (key,)).fetchone()
    if not row or row[0] != runtime._key(request_id) or row[2] != state.investigation_version or not row[4]:
        raise StaleReview("Missing or superseded document review")
    packet = _decode(Packet, row[3])
    record = _decode(Record, row[4])
    decision = record.decision
    if (decision.request != packet.request or packet.sources != record.sources
            or decision.request_id != request_id or str(decision.result_id) != row[1]
            or decision.investigation_id != state.investigation_id
            or decision.evidence_version != state.evidence_version
            or decision.investigation_version + 1 != state.investigation_version):
        raise StaleReview("Document review identity mismatch")
    if db.execute("SELECT 1 FROM sqlite_schema WHERE name='review_requests'").fetchone() and db.execute(
            "SELECT 1 FROM review_requests WHERE investigation_id=? AND version>=?", (key, row[2])).fetchone():
        raise StaleReview("Conflicting review activity")
    return record
