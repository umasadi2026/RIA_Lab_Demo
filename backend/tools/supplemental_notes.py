"""T06. Internal, isolated retrieval of one frozen synthetic narrative."""
import json
import os
import stat
from datetime import date
from hashlib import sha256
from pathlib import Path
from typing import Literal, get_args

from pydantic import BaseModel, UUID4

from backend.contracts.common import Contract, Text
from backend.traceability.tools import NotesAudit, ScopeError

_ROOT = Path(__file__).resolve().parents[2]
_PIN = "9dd1d12ee95f0ab059030a78ff514fe4d5fc56facc34443f85ab139f878e8bf6"
Experiment = Literal["EXP-01", "EXP-02", "EXP-03", "EXP-04", "EXP-05"]
_FILES = {key: key + ".json" for key in get_args(Experiment)}
_DATASET = "RIA-WP08B-CLM-001"
_BASELINE = "RIA-WP02 V1.0"
_DEPTS = ("Scheduling", "Billing", "Authorization")


class Selectors(BaseModel):
    model_config = Contract.model_config
    claim_id: Literal["CLM-001"]
    experiment_id: Experiment
    dataset_version: Literal["1.0"]


class Note(BaseModel):
    model_config = Contract.model_config
    note_id: str
    experiment_id: Experiment
    claim_id: Literal["CLM-001"]
    source_department: Literal["Scheduling", "Billing", "Authorization"]
    recorded_date: str
    note_text: Text
    synthetic: Literal[True]
    version: Literal["1.0"]


class Assignment(Contract):
    """Trusted setup retains this receipt reference across restart, outside request data."""
    run_id: UUID4
    experiment_id: Experiment
    receipt_sha256: str
    file_id: int


class Attempt(Contract):
    attempt_id: UUID4
    invocation_id: UUID4
    receipt: str
    start_event: UUID4 | None = None
    end_event: UUID4 | None = None


class Retrieved(Attempt, Selectors):
    status: Literal["retrieved"] = "retrieved"
    reason: Literal["verified"] = "verified"
    dataset_id: Literal["RIA-WP08B-CLM-001"] = _DATASET
    baseline: Literal["RIA-WP02 V1.0"] = _BASELINE
    classification: Literal["supplemental_operational_only"] = "supplemental_operational_only"
    synthetic: Literal[True] = True
    provenance: Text
    manifest_sha256: str
    file_sha256: str
    source: str
    notes: tuple[Note, Note, Note]


class Failure(Attempt):
    status: Literal["rejected", "unavailable"]
    reason: Literal["invalid_request", "claim_mismatch", "selection_required",
                    "unknown_experiment", "version_mismatch", "scope_mismatch",
                    "manifest_integrity", "file_integrity", "unsafe_source",
                    "source_unavailable", "invalid_note_set", "note_binding"]


class _Invalid(ValueError):
    pass


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("Duplicate key")
    return obj


def _decode(raw):
    return json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)


def _selectors(request):
    if type(request) is Selectors:
        request = vars(request)
    if type(request) is not dict or any(type(k) is not str or type(v) is not str
                                        for k, v in request.items()):
        raise _Invalid("invalid_request")
    if "experiment_id" not in request:
        raise _Invalid("selection_required")
    if request.keys() != Selectors.model_fields.keys():
        raise _Invalid("invalid_request")
    if request["claim_id"] != "CLM-001":
        raise _Invalid("claim_mismatch")
    if request["experiment_id"] not in _FILES:
        raise _Invalid("unknown_experiment")
    if request["dataset_version"] != "1.0":
        raise _Invalid("version_mismatch")
    return Selectors(**request)


def _checked(path):
    info = path.lstat()
    if (stat.S_ISLNK(info.st_mode)
            or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise _Invalid("unsafe_source")
    return info


def _read(root, relative):
    if relative.anchor or ".." in relative.parts:
        raise _Invalid("unsafe_source")
    path = root
    for part in relative.parts:
        path /= part
        before = _checked(path)
    if (not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or not before.st_ino
            or path.resolve(strict=True) != path):
        raise _Invalid("unsafe_source")
    with path.open("rb") as stream:
        fd = stream.fileno()
        opened = os.fstat(fd)
        if not os.path.samestat(before, opened) or opened.st_nlink != 1:
            raise _Invalid("unsafe_source")
        if os.name == "nt":
            import ctypes
            import msvcrt
            buf = ctypes.create_unicode_buffer(32768)
            size = ctypes.windll.kernel32.GetFinalPathNameByHandleW(
                ctypes.c_void_p(msvcrt.get_osfhandle(fd)), buf, len(buf), 0)
            if not 0 < size < len(buf) or buf.value != "\\\\?\\" + str(path):
                raise _Invalid("unsafe_source")
        data = stream.read()
        after = _checked(path)
        if (not os.path.samestat(opened, after) or after.st_nlink != 1
                or before.st_mtime_ns != after.st_mtime_ns or before.st_size != len(data)
                or after.st_size != len(data)
                or path.resolve(strict=True) != path):
            raise _Invalid("unsafe_source")
        return data, after.st_ino


def _manifest(raw, name):
    manifest = _decode(raw)
    if (set(manifest) != {"dataset_id", "version", "synthetic", "provenance", "scope",
                          "baseline", "claim_id", "experiment_count", "note_count",
                          "hash_algorithm", "files"}
            or manifest["dataset_id"] != _DATASET or manifest["version"] != "1.0"
            or manifest["synthetic"] is not True or manifest["baseline"] != _BASELINE
            or manifest["claim_id"] != "CLM-001" or manifest["experiment_count"] != 5
            or manifest["hash_algorithm"] != "SHA-256 over exact UTF-8 file bytes with LF and final newline"
            or manifest["scope"] != "One independent variation per run. Never combine variants or append to the Golden Set."
            or manifest["note_count"] != 15 or len(manifest["files"]) != 5):
        raise _Invalid("manifest_integrity")
    hashes = {}
    for row in manifest["files"]:
        if (set(row) != {"path", "note_count", "sha256"} or row["note_count"] != 3
                or len(row["sha256"]) != 64 or bytes.fromhex(row["sha256"]).hex() != row["sha256"]):
            raise _Invalid("manifest_integrity")
        hashes[row["path"]] = row["sha256"]
    if set(hashes) != set(_FILES.values()):
        raise _Invalid("manifest_integrity")
    return hashes[name], manifest["provenance"]


def _notes(raw, experiment):
    try:
        rows = _decode(raw)
        if type(rows) is not list or len(rows) != 3:
            raise ValueError
        notes = []
        for i, (row, department) in enumerate(zip(rows, _DEPTS), 1):
            if type(row) is not dict or row.get("synthetic") is not True:
                raise ValueError
            note = Note.model_validate(row)
            if (note.note_id != f"{experiment}-N{i}" or note.experiment_id != experiment
                    or note.source_department != department):
                raise _Invalid("note_binding")
            if date.fromisoformat(note.recorded_date).isoformat() != note.recorded_date:
                raise ValueError
            notes.append(note)
        return tuple(notes)
    except _Invalid:
        raise
    except (ValueError, RecursionError):
        raise _Invalid("invalid_note_set") from None


def _retrieve(selection, refs):
    folder = Path("data/supplemental/wp08_v1")
    raw, _ = _read(_ROOT, folder / "manifest.json")
    refs.update(manifest_sha256=sha256(raw).hexdigest(), expected_manifest=_PIN)
    if refs["manifest_sha256"] != _PIN:
        raise _Invalid("manifest_integrity")
    name = _FILES[selection.experiment_id]
    digest, provenance = _manifest(raw, name)
    refs.update(expected_file=digest, source=name)
    raw, _ = _read(_ROOT, folder / name)
    refs["file_sha256"] = sha256(raw).hexdigest()
    if refs["file_sha256"] != digest:
        raise _Invalid("file_integrity")
    notes = _notes(raw, selection.experiment_id)
    refs.update(note_ids=[n.note_id for n in notes], count=len(notes))
    return dict(**selection.model_dump(), notes=notes, source=name, provenance=provenance,
                file_sha256=digest, manifest_sha256=_PIN)


def _binding(parent, experiment, version):
    return dict(investigation_id=str(parent.investigation_id), run_id=str(parent.run_id),
                task_id=str(parent.task_id), parent_invocation_id=str(parent.invocation_id),
                parent_attempt_id=str(parent.attempt_id), state_version=version,
                dataset_id=_DATASET, dataset_version="1.0", baseline=_BASELINE,
                claim_id="CLM-001", experiment_id=experiment, manifest_sha256=_PIN)


def _filename(parent):
    return Path(f"t06-{parent.run_id}-assignment.json")


def assign_experiment(parent, experiment: Experiment) -> Assignment:
    """Trusted fixture setup only. Exclusive creation, never called during retrieval."""
    if type(experiment) is not str or experiment not in _FILES:
        raise ScopeError
    version, events = NotesAudit.scope(parent)
    if any(e.tool_name == "get_supplemental_notes" for e in events):
        raise ScopeError
    root = NotesAudit.root()
    name = _filename(parent)
    binding = _binding(parent, experiment, version)
    with (root / name).open("x", encoding="utf-8") as f:
        json.dump(binding, f)
    raw, identity = _read(root, name)
    if _decode(raw) != binding:
        raise ScopeError
    return Assignment(run_id=parent.run_id, experiment_id=experiment,
                      receipt_sha256=sha256(raw).hexdigest(), file_id=identity)


def _verify(audit, assignment):
    if type(assignment) is not Assignment or assignment.run_id != audit.parent.run_id:
        raise ScopeError
    try:
        raw, identity = _read(audit.directory, _filename(audit.parent))
        if (identity != assignment.file_id or sha256(raw).hexdigest() != assignment.receipt_sha256
                or _decode(raw) != _binding(audit.parent, assignment.experiment_id, audit.version)):
            raise ScopeError
    except (ValueError, OSError, RecursionError):
        raise ScopeError from None


def get_supplemental_notes(request: Selectors | dict, *, parent, assignment: Assignment | None = None
                           ) -> Retrieved | Failure:
    audit = NotesAudit()
    payload = None
    try:
        audit.begin(parent, assignment if type(assignment) is Assignment else None)
        selection = _selectors(request)
        _verify(audit, assignment)
        if selection.experiment_id != assignment.experiment_id:
            raise ScopeError
        audit.refs.update(selection.model_dump(), assignment=assignment.receipt_sha256)
        try:
            payload = _retrieve(selection, audit.refs)
        except OSError:
            raise _Invalid("source_unavailable") from None
        _verify(audit, assignment)
        status, reason = "retrieved", "verified"
    except ScopeError:
        status, reason = "rejected", "scope_mismatch"
    except _Invalid as exc:
        reason = str(exc)
        status = "rejected" if reason in {"invalid_request", "selection_required", "unknown_experiment",
                                          "claim_mismatch", "version_mismatch"} else "unavailable"
    except Exception:
        audit.failed()
    links = audit.finish(status, reason)
    if status == "retrieved":
        return Retrieved(**links, **payload)
    return Failure(**links, status=status, reason=reason)
