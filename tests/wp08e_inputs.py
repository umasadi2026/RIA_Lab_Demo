"""D38 disposable CLM-001 input preparation. No comparison or provider path."""
import json
import os
import sys
from contextlib import contextmanager, nullcontext
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from time import monotonic_ns
from unittest.mock import patch
from uuid import UUID, uuid4

from backend import investigations as states, traceability as trace
from backend.agents import a05_runtime as runtime
from backend.tools import supplemental_notes as notes
from tests.integration import test_a05_runtime as base_setup
from tests.integration import test_case_evidence as predecessors
from tests.integration import test_supplemental_notes as note_setup

VARIANTS = tuple(f"EXP-0{i}" for i in range(1, 6))
VERSION = "WP08E.1/1.0"
POLICY = "cfd234802445c8ddf34bfd94f5041d660521e1cb490efae451d421ae9b228211"


def require(condition):
    if not condition:
        raise ValueError("Unverified experimental input")


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False,
                      separators=(",", ":")).encode("utf-8")


def digest(raw):
    return sha256(raw).hexdigest()


def save(path, raw):
    with path.open("xb") as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())


def inventory(folder):
    require(folder.resolve(strict=True) == folder and not folder.is_junction())
    return {p.name: digest(notes._read(folder, Path(p.name))[0]) for p in folder.iterdir()}


@contextmanager
def disposable(folder):
    require(folder.resolve(strict=True) == folder and folder != states._RUNTIME
            and not folder.is_junction() and states._evaluation_root.get() is None)
    token = states._evaluation_root.set(folder)
    try:
        yield
    finally:
        states._evaluation_root.reset(token)


def inspect_base(folder, rid):
    before = inventory(folder)
    with disposable(folder):
        view = runtime.get_assessment(rid, purpose="current_review", claim_id="CLM-001")
        detail = view.record
        r, p = detail.result, detail.package
        state = states.get_state(r.investigation_id)
        events = trace.timeline(r.investigation_id, r.run_id)
        require(view.inspection_only and not view.execution_authorized and view.request_id is None
                and r.disposition == "supported" and r.human_approval_required and r.simulation_only
                and not r.execution_authorized and state.review_status == "approval_pending"
                and state.decision_id is None and events[-1].event_id == detail.terminal_event_id
                and all(e.tool_name != "get_supplemental_notes" for e in events))
    record, = p.authorization.records
    f = p.financial
    require((f.currency, f.billed_cents, f.expected_payment_cents, f.paid_amount_cents,
             f.saved_exposure_cents, f.recalculated_cents, f.reconciled_cents,
             r.potential_exposure_cents) == ("USD", 120000, 80000, 0, 80000, 80000, 80000, 80000))
    require(record.approval_status == "APPROVED" and record.source.source_id == "AR-001"
            and r.correction.proposed_value == record.authorization_id == "AUTH-4601"
            and p.claim.frozen_source.authorization_reference is None
            and p.policy.original == r.policy_reference and digest(r.policy_reference.excerpt.encode()) == POLICY)
    projection = dict(claim_id=r.claim_id, submitted_reference=p.authorization.submitted_reference,
                      authorization_reference=record.authorization_id,
                      service_date=p.claim.frozen_source.service_date,
                      effective_start=record.effective_start.isoformat(), effective_end=record.effective_end.isoformat())
    identity = r.model_dump(mode="json", include={"result_id", "investigation_id", "run_id", "task_id",
                                                  "invocation_id", "attempt_id", "investigation_version",
                                                  "evidence_version", "recommendation_version"})
    binding = dict(**identity, start=str(detail.start_event_id), terminal=str(detail.terminal_event_id),
                   saved=detail.saved_version, saved_evidence=detail.saved_evidence_version,
                   review=state.review_status, assessment_sha256=view.digest,
                   package_sha256=digest(p.model_dump_json().encode()), policy_page_sha256=POLICY,
                   projection_sha256=digest(canonical(projection)), files=before,
                   sources=["claims/CLM-001", "authorizations/AR-001", "DOC-005 p.1 POL-001 V1.0"])
    require(before == inventory(folder))
    return projection, binding


def establish(folder):
    folder.mkdir()
    case = base_setup.Runtime()
    try:
        with patch.object(predecessors, "TemporaryDirectory", return_value=nullcontext(folder)):
            case.setUp()
        case.seed(1)
        rid = case.run_case()
    finally:
        case.doCleanups()
    return inspect_base(folder, rid)


def retrieve(folder, exp):
    folder.mkdir()
    case = note_setup.Retrieval()
    try:
        with patch.object(note_setup, "TemporaryDirectory", return_value=nullcontext(folder)):
            case.setUp()
        started = monotonic_ns()
        status = "failed"
        try:
            case.setup_run(exp)
            result = case.read()
            require(isinstance(result, notes.Retrieved))
            case.check_trace(result, "ok")
            require(states.get_history(case.meta.investigation_id) == (case.state,))
            status = "succeeded"
        finally:
            trace.append(case.parent.model_copy(update=dict(
                event_id=uuid4(), timestamp=datetime.now(UTC), status=status,
                duration_ms=(monotonic_ns() - started) // 1_000_000)))
        parent, opening, closing, end = case.events()
        require(parent == case.parent and end.status == "succeeded"
                and end.attempt_id == parent.attempt_id and opening.status == "running"
                and closing.status == "succeeded")
        return result, case.assignment, parent
    finally:
        case.doCleanups()


def check_notes(folder, exp, assignment, result, parent):
    require(result.experiment_id == exp == assignment.experiment_id and assignment.run_id == parent.run_id)
    raw, identity = notes._read(folder, notes._filename(parent))
    require(identity == assignment.file_id and digest(raw) == assignment.receipt_sha256
            and notes._decode(raw) == notes._binding(parent, exp, 1))
    source = Path("data/supplemental/wp08_v1")
    manifest, _ = notes._read(notes._ROOT, source / "manifest.json")
    require(digest(manifest) == notes._PIN == result.manifest_sha256)
    name = exp + ".json"
    expected, provenance = notes._manifest(manifest, name)
    original, _ = notes._read(notes._ROOT, source / name)
    require(expected == digest(original) == result.file_sha256 and result.source == name
            and result.provenance == provenance and result.notes == notes._notes(original, exp))
    start = notes._decode(notes._read(folder, Path(f"t06-{result.attempt_id}-start.json"))[0])
    end = notes._decode(notes._read(folder, Path(f"t06-{result.attempt_id}-end.json"))[0])
    require(start["status"] == "running" and end["status"] == "retrieved"
            and end["reason"] == "verified" and end["refs"]["assignment"] == digest(raw)
            and end["refs"]["experiment_id"] == exp and end["refs"]["file_sha256"] == expected
            and end["refs"]["note_ids"] == [n.note_id for n in result.notes]
            and end["start_event"] == str(result.start_event) and end["end_event"] == str(result.end_event)
            and end["parent_invocation_id"] == str(parent.invocation_id))
    for receipt in (start, end):
        require(receipt["tool"] == "get_supplemental_notes"
                and receipt["attempt_id"] == str(result.attempt_id)
                and receipt["invocation_id"] == str(result.invocation_id))


def prepare(root):
    """Single writer. Only a complete run returns a manifest pin for custody."""
    require(states._evaluation_root.get() is None and root.resolve() == root
            and root != states._RUNTIME and root.name == "inputs")
    root.mkdir()
    base = root / "assessment"
    projection, binding = establish(base)
    rid = UUID(binding["result_id"])
    runs, investigations = {binding["run_id"]}, {binding["investigation_id"]}
    packets = {}
    for exp in VARIANTS:
        require(inspect_base(base, rid) == (projection, binding))
        folder = root / exp
        result, assignment, parent = retrieve(folder, exp)
        check_notes(folder, exp, assignment, result, parent)
        require(str(parent.run_id) not in runs and str(parent.investigation_id) not in investigations)
        runs.add(str(parent.run_id))
        investigations.add(str(parent.investigation_id))
        data = result.model_dump(mode="json")
        values = data.pop("notes")
        raw = canonical(dict(assessment=projection, notes=values))
        save(folder / "input.json", raw)
        packets[exp] = dict(parent=parent.model_dump(mode="json"), state_version=1,
                            assignment=assignment.model_dump(mode="json"), retrieval=data,
                            note_hashes=[digest(canonical(n)) for n in values], files=inventory(folder))
        require(inspect_base(base, rid) == (projection, binding))
        print(exp, "separate T06 verified, base unchanged and current", digest(raw), flush=True)
    raw = canonical(dict(version=VERSION, baseline_commit="1ff3770ae3454f2fa3cc99eab87fdfe87dcde166",
                         assessment=binding, packets=packets))
    save(root / "manifest.json", raw)
    return digest(raw)


def read_packet(root, pin, exp):
    """Trusted root and separately retained manifest pin. Return only the selected business bytes."""
    require(exp in VARIANTS and root.resolve(strict=True) == root and not root.is_junction())
    raw, _ = notes._read(root, Path("manifest.json"))
    require(digest(raw) == pin)
    manifest = notes._decode(raw)
    require(manifest["version"] == VERSION and tuple(manifest["packets"]) == VARIANTS)
    entry = manifest["packets"][exp]
    folder = root / exp
    require(entry["state_version"] == 1 and inventory(folder) == entry["files"])
    packet, _ = notes._read(folder, Path("input.json"))
    require(digest(packet) == entry["files"]["input.json"])
    data = notes._decode(packet)
    parent = trace.Record.model_validate_json(canonical(entry["parent"]))
    assignment = notes.Assignment.model_validate_json(canonical(entry["assignment"]))
    result = notes.Retrieved.model_validate_json(canonical(dict(**entry["retrieval"], notes=data["notes"])))
    check_notes(folder, exp, assignment, result, parent)
    with disposable(folder):
        meta = states.get_investigation(parent.investigation_id)
        require(meta.active and meta.claim_id == "CLM-001" and meta.run_id == parent.run_id
                and meta.current_version == entry["state_version"])
        start, tool, terminal, end = trace.timeline(meta.investigation_id, meta.run_id)
        require(start == parent and parent.agent_id == "A05" and parent.kind == "runtime"
                and start.status == tool.status == "running" and end.status == terminal.status == "succeeded"
                and end.attempt_id == parent.attempt_id and end.invocation_id == parent.invocation_id
                and tool.event_id == result.start_event and terminal.event_id == result.end_event
                and terminal.outcome == "ok")
        for event in (tool, terminal):
            require(event.tool_name == "get_supplemental_notes" and event.attempt_id == result.attempt_id
                    and event.invocation_id == result.invocation_id and event.task_id == parent.task_id
                    and event.parent_invocation_id == parent.invocation_id and not event.evidence)
    require(entry["note_hashes"] == [digest(canonical(n)) for n in data["notes"]])
    binding = manifest["assessment"]
    projection, current = inspect_base(root / "assessment", UUID(binding["result_id"]))
    require(current == binding and packet == canonical(dict(assessment=projection, notes=data["notes"]))
            and inventory(folder) == entry["files"])
    return packet


if __name__ == "__main__":
    print("writer", os.getpid(), flush=True)
    print("manifest", prepare(Path(sys.argv[1]).absolute()))
