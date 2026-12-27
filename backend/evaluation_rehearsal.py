"""Disposable, single-process WP07F rehearsal. Never a live runner or scoring input."""
import json
from contextlib import contextmanager
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock
from unittest.mock import patch
from uuid import uuid4

from backend import evaluation_budget as ledger, investigations as states, pilot, traceability
from backend.agents import a02_runtime, a03_runtime, a04_runtime, a04_model as model
from backend.contracts import InvestigationState
from backend.tools import sources

CASES = tuple(ledger.Case(*pair) for pair in ledger._PAIRS)
_LOCK = Lock()
_ROOT = None
_RECEIPT = "47D39953FF393EF1BF4341CF8B08CBF4AE1B5831A7E93441522B0653B0862115"
_HISTORY = {
    "investigations.db": "CFC5000B122CA666AF791AEB74927742DA0F977A220D9453BFC305656955AA10",
    "reports/WP07_E2_LivePilot_V1.0.md": "7234E6B52AB0DB3509521C2073FA408FCD5CFC1300B8D4D91D28A9F45A3C5859",
    "reports/WP07_E2_RecoveryPacket_V1.0.json": "81FFB2A8462D5280E162475593E345BF270CC561C2D92C2D03F489A214D2432D",
}


def _now():
    return datetime.now(UTC).isoformat()


def _digest(data):
    return sha256(data).hexdigest().upper()


def _json(value):
    return json.dumps(value, sort_keys=True, allow_nan=False, ensure_ascii=False).encode()


def _guard():
    if _ROOT is None or states._RUNTIME != _ROOT or ledger._RUNTIME != _ROOT:
        raise RuntimeError("Disposable scope required")


def _seal(name, data):
    _guard()
    if Path(name).name != name or not name.endswith(".json"):
        raise ValueError("Invalid capture path")
    raw = _json(dict(simulated=True, custodian="offline-rehearsal", rubric=_RECEIPT,
                     sealed_at=_now(), **data))
    with (_ROOT / name).open("xb") as out:
        out.write(raw)
    ref = dict(name=name, size=len(raw), sha256=_digest(raw))
    _read(ref)
    return ref


def _read(ref):
    _guard()
    name = ref["name"]
    if Path(name).name != name or not name.endswith(".json"):
        raise ValueError("Invalid reference")
    path = _ROOT / name
    if path.is_symlink() or not path.is_file() or path.stat().st_nlink != 1:
        raise ValueError("Missing or redirected capture")
    raw = path.read_bytes()
    if len(raw) != ref["size"] or _digest(raw) != ref["sha256"]:
        raise ValueError("Capture mismatch")
    data = json.loads(raw)
    if data.get("simulated") is not True:
        raise ValueError("Missing simulation marker")
    return data


def verify(receipt):
    """Verify against the separately retained in-memory batch receipt."""
    batch = _read(receipt)
    if batch["schema"] != "batch-v1" or batch["rubric"] != _RECEIPT:
        raise ValueError("Incorrect manifest")
    for ref in batch["artifacts"]:
        if _read(ref)["batch"] != batch["batch"]:
            raise ValueError("Wrong batch")
    return batch


def _sources():
    pilot._integrity()
    return {k: _digest(sources.resolve_source(k).read_bytes()) for k in sources._FILES}


def _check(case, key, pins):
    _guard()
    state = states.get_state(key)
    prepared = model._observer.get().prepared
    task = prepared.task
    if (case not in CASES or not states.get_investigation(key).active
            or state.review_status != "none" or state.decision_id or state.recommendation_version
            or state.claim_id != case.claim or state.investigation_version != 3
            or state.evidence_version != 3 or state.status != "blocked"
            or task.investigation_id != key or task.claim_id != case.claim
            or task.investigation_version != 3 or prepared.limitations
            or tuple(d.reference.source_id for d in prepared.documents) != (case.document,)
            or _sources() != pins):
        raise ValueError("Invalid dispatch context")
    return prepared.documents[0]


def _exchange(case, kind, log):
    phase = ledger.status(case)
    if phase != kind + "_unknown":
        raise ValueError("Consumption missing")
    log.append(dict(kind=kind, id=str(uuid4()), timestamp=_now(), phase=phase))
    return log[-1]


def _script(case, key, pins, log, fault):
    """Lazy single reply. Only the standard Simulation consumes this iterator."""
    doc = _check(case, key, pins)
    ledger.reserve(case)
    ledger.consume_count(case)
    count = _exchange(case, "count", log)
    if fault == "count_timeout":
        yield model.Reply(error="timeout")
        return
    count["body"] = '{"simulated":true,"input_tokens":100}'
    ledger.record_count(case, json.loads(count["body"])["input_tokens"])
    _check(case, key, pins)
    ledger.consume_interpretation(case, model=ledger.MODEL, max_output=4000)
    event = _exchange(case, "interpretation", log)
    if fault == "timeout":
        yield model.Reply(error="timeout")
        return
    page = doc.pages[0]
    citation = dict(kind="page", source_id=case.document, source_version="1.0",
                    page_number=page.page_number, origin="model_extracted",
                    excerpt=page.text.strip().splitlines()[0][:80])
    raw = json.dumps(dict(document_id=case.document, source_version="1.0", outcome="uncertain",
                          gaps=["Simulated only"], decisions=[dict(decision_id="simulated",
                          intent="ambiguous", passages=[dict(fields=["intent"], page=citation)])]))
    if fault == "malformed":
        raw = "{"
    outputs = 4001 if fault == "usage" else 20
    event.update(body=raw, input_tokens=100, output_tokens=outputs)
    if len(raw.encode()) > model.Limits().response_bytes:
        raise ValueError("Response too large")
    try:
        ledger.record_usage(case, inputs=100, outputs=outputs)
    except ledger.Rejected:
        event["error"] = "invalid_usage"
        yield model.Reply(raw=raw, error="model_error")
        return
    event["cost_nanos"] = 100 * 1000 + outputs * 5000
    yield model.Reply(raw, dict(input_tokens=100, output_tokens=outputs,
                                cost_usd_micros=event["cost_nanos"] // 1000))


def _prerequisites(case):
    state = InvestigationState(claim_id=case.claim, investigation_version=1, evidence_version=1,
                               status="pending", evidence_status="missing")
    meta = states.create_investigation(state)
    return meta.investigation_id


def _upstream(case, key):
    first = a02_runtime.run_a02(key, expected_version=1)
    if first.saved_version != 2 or first.result.business_outcome != "authorization_investigation_warranted":
        raise ValueError("A02 ineligible")
    prior = a03_runtime.run_a03(key, claim_id=case.claim, expected_version=2, upstream=first.result)
    if (prior.saved_version != 3 or prior.result.suggested_next_step != "A04"
            or prior.result.pending_documents != (case.document,)):
        raise ValueError("A03 scope mismatch")
    return prior


def _execute(case, data, fault):
    _guard()
    key = _prerequisites(case)
    try:
        prior = _upstream(case, key)
        sim = model.Simulation(_script(case, key, data["pins"], data["exchanges"], fault))
        run = a04_runtime.run_a04(key, expected_version=3, a03_invocation_id=prior.result.invocation_id,
                                  a03_result_id=prior.result_id, simulation=sim)
        data["execution"] = run.model_dump(mode="json")
        if (run.saved_version != 4 or run.result.verification_status != "unverified"
                or ledger.status(case) != "complete" or len(run.attempts) != 1
                or len(data["exchanges"]) != 2 or not run.result.interpretations
                or run.attempts[0].reply.raw != data["exchanges"][1].get("body")
                or not data["exchanges"][0].get("body") or not run.attempts[0].usage
                or run.result.grounding != "supported"):
            raise ValueError("Incomplete rehearsal")
        return key, run.result.invocation_id
    finally:
        run_id = states.get_investigation(key).run_id
        data["trace"] = [e.model_dump(mode="json") for e in traceability.timeline(key, run_id)]
        data["versions"] = [s.model_dump(mode="json") for s in states.get_history(key)]
        data["phase"] = ledger.status(case)
        data["reserved_nanos"] = ledger.CASE_NANOS if data["phase"] else 0


def run_batch(*, fault=None):
    _guard()
    if fault not in (None, "count_timeout", "timeout", "malformed", "usage"):
        raise ValueError("Unknown rehearsal")
    batch = str(uuid4())
    pins = _sources()
    for path, expected in _HISTORY.items():
        if _digest((pilot.ROOT / "runtime" / path).read_bytes()) != expected:
            raise ValueError("Historical evidence drift")
    slots = {c.claim: "unattempted" for c in CASES}
    refs = [_seal("reuse.json", dict(batch=batch, schema="reuse-v1", claim="CLM-002",
                  document="DOC-001", retrospective=True, references=_HISTORY,
                  investigation="f4480e17-0f97-486f-a532-fdd1acd0950f",
                  review_request="91d37d76-035c-4ba7-a9a8-743baade07db",
                  review_version=4, successor_version=5, mapping="D28-v1"))]
    code = {str(p.relative_to(pilot.ROOT)): _digest(p.read_bytes())
            for p in (pilot.ROOT / "backend").rglob("*.py")}
    for case in CASES:
        data = dict(batch=batch, schema="original-v1", claim=case.claim, document=case.document,
                    pins=pins, exchanges=[], model_profile=ledger.MODEL, started=_now(),
                    prior=refs[-1]["sha256"], schema_version="DocumentInterpretation/a04-1.0",
                    prompt=model.VERSION, prompt_hash=_digest(model.PROMPT.encode()),
                    schema_hash=_digest(_json(model.DocumentInterpretation.model_json_schema())))
        slots[case.claim] = "blocked"
        try:
            try:
                key, invocation = _execute(case, data, fault)
            except Exception as exc:
                data["error"] = type(exc).__name__
            original = _seal(case.document + ".json", data)
            refs.append(original)
            _read(original)
            if "error" in data:
                break
            packet = a04_runtime.request_review(key, version=4, invocation_id=invocation)
            refs.append(_seal(case.document + "-review.json", dict(batch=batch, schema="review-v1",
                        original=original["sha256"], request=str(packet.request.request_id),
                        decision=None, downstream=None)))
            _read(refs[-1])
            slots[case.claim] = "review_pending"
        except Exception as exc:
            slots[case.claim] = "blocked:" + type(exc).__name__
            break
    receipt = _seal("batch.json", dict(batch=batch, schema="batch-v1", prior=None,
                    code=code, slots=slots, artifacts=refs, profile="WP07F.1B.2",
                    pairs={c.claim: c.document for c in CASES},
                    controls={f"C{i}": "separate offline test" for i in range(1, 6)},
                    exclusions=[f"CLM-{n:03}" for n in (1, 3, 4, 8, 9, 10)]))
    verify(receipt)
    return receipt


@contextmanager
def rehearsal():
    """Exclusive disposable test process only. No caller-supplied database path."""
    global _ROOT
    if not _LOCK.acquire(blocking=False):
        raise RuntimeError("Rehearsal already active")
    try:
        with TemporaryDirectory(prefix="simulated-a04-") as folder:
            root = Path(folder).resolve()
            with patch.object(states, "_RUNTIME", root), patch.object(ledger, "_RUNTIME", root):
                states.initialize()
                traceability.initialize()
                a03_runtime.initialize()
                a04_runtime.initialize()
                ledger.initialize()
                _ROOT = root
                yield root
                _ROOT = None
    finally:
        _ROOT = None
        _LOCK.release()
