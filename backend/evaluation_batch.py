"""One WP07F batch. Creation is exclusive, reopening is for inspection only."""
import http.client
import json
import os
import sys
from contextvars import ContextVar
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from backend import evaluation_budget as ledger, evaluation_rehearsal as base
from backend import investigations as states, pilot, traceability
from backend.agents import a03_runtime, a04_runtime, a04_openai as api
from backend.agents.a04_evaluation import Evaluation, _current

_OWNER_GRANT = False
_CONTINUATION_GRANT = False
_authorized = ContextVar("wp07f_authorized", default=None)
_LIVE = pilot.ROOT / "runtime" / "evaluation" / "wp07f-live-v1"
_CONTINUATION = _LIVE.with_name("wp07f-untouched-v1")
_S2 = "CD3C0D5007EB41BE6BA90D5E4C8E55031FB7ADA8B1649DC5F2B55B1481D7B0DD"
_LINK = dict(original_batch="4ba3588c-0287-4e46-a9c3-b772127fee6d",
             terminal="9D303876886FF62479FE1CF0F20F6409C2E4D6E89474C5574F3077355EE7B66A",
             marker="017789588E62E96907A8F068548EF708CAD2B1CC2D98E30530B0675DC6487A2E",
             amendment="B91179892EA3A0B11EA123E56898418C1B9C7A9BB4988F857C0ECB95FB8272C5",
             original_rubric=base._RECEIPT, capture="safe-final-v1")
_TWO_CONFIRM = "AUTHORIZE WP07F DOC-003 DOC-004 USD 0.070 TERMS AND CUSTODY VERIFIED"
_PUBLIC = {
    "EvaluationScopeFreeze": "32E1F6F5A928C586FBBDC1DFD097DB455721D05EC621816A18691A6B31D9EC69",
    "CustodianPrompt": "8ED1C4F1DF89D782B76F6D860E58F85758CF8C24FCF55DAE8255F82F6BF0D015",
}
_CONFIRM = "AUTHORIZE WP07F THREE PAIRS USD 0.105 TERMS AND CUSTODY VERIFIED PRIOR BILLING RECONCILED"


def _integrity():
    pilot._check_policy()
    if (api._LIVE_APPROVED or ledger.MODEL != api.MODEL or ledger.CASE_NANOS != api.RESERVE
            or base._RECEIPT != "47D39953FF393EF1BF4341CF8B08CBF4AE1B5831A7E93441522B0653B0862115"
            or ledger.TOTAL_NANOS != 105000000 or (ledger.MAX_INPUT, ledger.MAX_OUTPUT) != (12000, 4000)
            or [(c.claim, c.document) for c in base.CASES] != [
                ("CLM-005", "DOC-002"), ("CLM-006", "DOC-003"), ("CLM-007", "DOC-004")]):
        raise ValueError("Scope or policy drift")
    for name, expected in {**base._HISTORY, **{
            f"reports/WP07_F1A_{key}_V1.1.md": value for key, value in _PUBLIC.items()}}.items():
        if base._digest((pilot.ROOT / "runtime" / name).read_bytes()) != expected:
            raise ValueError("Custody mismatch")
    return base._sources()


def _write(path, data):
    raw = base._json(data)
    with path.open("xb") as out:
        out.write(raw)
        out.flush()
        os.fsync(out.fileno())
    if path.read_bytes() != raw:
        raise ValueError("Incomplete capture")
    return dict(name=path.name, size=len(raw), sha256=base._digest(raw))


def _safe(path):
    if path.is_symlink() or path.is_junction() or (path.is_file() and path.stat().st_nlink != 1):
        raise ValueError("Redirected evaluation storage")


def _verify_artifacts(root, refs):
    names = set()
    for ref in refs:
        name = ref["name"]
        if Path(name).name != name or name in names:
            raise ValueError("Invalid artifact reference")
        names.add(name)
        _safe(root / name)
        content = (root / name).read_bytes()
        if len(content) != ref["size"] or base._digest(content) != ref["sha256"]:
            raise ValueError("Artifact changed")
    return names


def inspect(root: Path, receipt: str):
    """Require an independent terminal receipt. Never create or repair missing stores."""
    _safe(root)
    path = root / "batch.json"
    _safe(path)
    raw = path.read_bytes()
    if base._digest(raw) != receipt:
        raise ValueError("Batch receipt mismatch")
    data = json.loads(raw)
    continued = "continuation" in data
    if data["rubric"] != (_S2 if continued else base._RECEIPT) or data["schema"] != "batch-v1":
        raise ValueError("Unrecognized manifest")
    if continued and (data["continuation"] != _LINK or
                      {k: v["document"] for k, v in data["slots"].items()} != dict(ledger.UNTOUCHED)):
        raise ValueError("Continuation mismatch")
    names = _verify_artifacts(root, data["artifacts"]) | {"batch.json"}
    if names != {p.name for p in root.iterdir()}:
        raise ValueError("Unexpected batch content")
    return data


def _check_continuation():
    prior = inspect(_LIVE, _LINK["terminal"])
    marker = _LIVE.with_suffix(".claimed")
    _safe(marker)
    amendment = pilot.ROOT / "runtime/reports/WP07_F1C2B_CustodyReview_V1.0.md"
    if (_OWNER_GRANT or prior["batch"] != _LINK["original_batch"] or prior["simulated"] is not False
            or base._digest(marker.read_bytes()) != _LINK["marker"]
            or base._digest(amendment.read_bytes()) != _LINK["amendment"]
            or ledger.CONTINUATION_NANOS != 70_000_000
            or ledger.UNTOUCHED != (("CLM-006", "DOC-003"), ("CLM-007", "DOC-004"))
            or any(prior["slots"][c] != dict(document=d, state="unattempted")
                   for c, d in ledger.UNTOUCHED)):
        raise ValueError("Continuation custody or scope mismatch")


class _Batch:
    def __init__(self, root, transport, *, continuation=False):
        self.root = root
        self.transport = transport
        self.mock = transport is not None
        self.batch = str(uuid4())
        self.refs = []
        self.slot = None
        self.sent = set()
        self.responses = set()
        self.pins = _integrity()
        self.continuation = continuation
        self.cases = base.CASES[1:] if continuation else base.CASES
        self.rubric = _S2 if continuation else base._RECEIPT
        self.link = {"continuation": _LINK} if continuation else {}
        self.slots = {c.claim: dict(document=c.document, state="unattempted") for c in self.cases}

    def _permitted(self):
        if self.continuation:
            _check_continuation()
            enabled = _CONTINUATION_GRANT and self.root == _CONTINUATION
        else:
            enabled = _OWNER_GRANT and not _CONTINUATION_GRANT and self.root == _LIVE
        return self.mock or (enabled and _authorized.get() is self)

    def check(self):
        if (_current.get() is not self or states._evaluation_root.get() != self.root
                or self.pins != _integrity() or self.slot not in self.cases or not self._permitted()):
            raise ValueError("Invalid batch context")
        _safe(self.root)
        _safe(self.root.parent)
        for name, original in self.stores.items():
            path = self.root / name
            _safe(path)
            if not path.is_file() or not os.path.samestat(original, path.stat()):
                raise ValueError("Missing store")
        names = _verify_artifacts(self.root, self.refs)
        if names | self.stores.keys() != {p.name for p in self.root.iterdir()}:
            raise ValueError("Conflicting artifacts")
        if not self.mock:
            if api.credential_error(os.environ.get("OPENAI_API_KEY")):
                raise PermissionError("Credential preflight failed")

    def save(self, kind, data):
        name = (self.slot.document + "-" if self.slot else "") + kind + ".json"
        entry = dict(schema=kind + "-v1", batch=self.batch, simulated=self.mock,
                     claim=self.slot.claim if self.slot else None, sealed_at=base._now(),
                     prior=self.refs[-1]["sha256"] if self.refs else None, data=data)
        ref = _write(self.root / name, entry)
        self.refs.append(ref)
        return ref

    def secret_echo(self, content, body):
        if self.mock:
            return False
        key = os.environ.get("OPENAI_API_KEY")
        return bool(api.credential_error(key) or key in content or key in json.dumps(body, ensure_ascii=False))

    def post(self, path, payload, correlation):
        self.check()
        phase = {api.COUNT: "count_unknown", api.CREATE: "interpretation_unknown"}[path]
        if ledger.status(self.slot) != phase or (self.slot, path) in self.sent:
            raise ValueError("Missing consumption")
        self.sent.add((self.slot, path))
        if self.mock:
            return self.transport(path, payload, correlation)
        key = os.environ.get("OPENAI_API_KEY")
        if api.credential_error(key) or key.encode() in payload:
            raise PermissionError("Invalid credential boundary")
        conn = http.client.HTTPSConnection("api.openai.com", timeout=api.TIMEOUT)
        try:
            conn.request("POST", path, payload, {"Authorization": "Bearer " + key,
                         "Content-Type": "application/json", "X-Client-Request-Id": correlation})
            response = conn.getresponse()
            data = response.read(api.MAX_BODY + 1)
            if os.environ.get("OPENAI_API_KEY") != key or key.encode() in data:
                raise PermissionError("Unsafe response")
            return response.status, data
        finally:
            conn.close()

    def execute(self, case):
        if case not in self.cases:
            raise ledger.Rejected("Outside batch scope")
        self.slot = case
        status = self.slots[case.claim]
        status["state"] = "incomplete"
        self.check()
        self.save("started", status)
        key = base._prerequisites(case)
        prior = base._upstream(case, key)
        run = a04_runtime.run_a04(key, expected_version=3, a03_invocation_id=prior.result.invocation_id,
                                  a03_result_id=prior.result_id, simulation=Evaluation(case, key))
        original = self.save("original", dict(execution=run.model_dump(mode="json"),
            phase=ledger.status(case), versions=[s.model_dump(mode="json") for s in states.get_history(key)],
            trace=[e.model_dump(mode="json") for e in traceability.timeline(key, run.run_id)]))
        if (run.saved_version != 4 or run.result.verification_status != "unverified"
                or run.result.grounding == "unsupported" or ledger.status(case) != "complete"):
            raise ValueError("Unusable result")
        self.check()
        request = a04_runtime.request_review(key, version=4, invocation_id=run.result.invocation_id).request
        self.save("review", dict(original=original["sha256"], request=str(request.request_id),
                                 evidence_version=4, decision=None))
        status.update(state="review_pending", request=str(request.request_id))

    def run(self):
        if not self._permitted():
            raise PermissionError("Live evaluation disabled")
        parent = self.root.parent
        for path in (parent.parent, parent, self.root):
            _safe(path)
        parent.mkdir(exist_ok=True)
        if self.root.exists():
            raise FileExistsError("Existing batch")
        if not self.mock and api.credential_error(os.environ.get("OPENAI_API_KEY")):
            raise PermissionError("Credential preflight failed")
        _write(parent / (self.root.name + ".claimed"), dict(batch=self.batch, simulated=self.mock))
        self.root.mkdir()
        self.save("start", dict(slots=self.slots, rubric=self.rubric, public=_PUBLIC, **self.link,
                  custodian="offline" if self.mock else "owner",
                  revision="WP07F.1C.3A" if self.continuation else "WP07F.1C.1",
                  schema_sha256=base._digest(base._json(api._schema())),
                  prompt_sha256=base._digest(base.model.PROMPT.encode()),
                  pins=self.pins, history=base._HISTORY, model=api.MODEL,
                  ceiling=ledger.CONTINUATION_NANOS if self.continuation else ledger.TOTAL_NANOS,
                  code={str(p.relative_to(pilot.ROOT)): base._digest(p.read_bytes())
                        for p in (pilot.ROOT / "backend").rglob("*.py")}))
        token = states._evaluation_root.set(self.root)
        current = _current.set(self)
        try:
            states.initialize()
            traceability.initialize()
            a03_runtime.initialize()
            a04_runtime.initialize()
            ledger.initialize(continuation=self.continuation)
            self.stores = {name: (self.root / name).stat()
                           for name in ("investigations.db", "reservations.db")}
            for case in self.cases:
                try:
                    self.execute(case)
                except Exception as exc:
                    self.slots[case.claim]["error"] = type(exc).__name__
                    break
            for name in ("investigations.db", "reservations.db"):
                content = (self.root / name).read_bytes()
                self.refs.append(dict(name=name, size=len(content), sha256=base._digest(content)))
            receipt = _write(self.root / "batch.json", dict(schema="batch-v1", batch=self.batch,
                simulated=self.mock, sealed_at=base._now(), rubric=self.rubric, slots=self.slots, **self.link,
                artifacts=self.refs, exclusions={f"CLM-{n:03}": None for n in (1, 3, 4, 8, 9, 10)},
                controls={k: None for k in ("C1-policy", "C2-routing", "C3-index", "C4-absent",
                          "C4-denied", "C5-reader", "C5-corrupt", "C5-empty")}))
            inspect(self.root, receipt["sha256"])
            return receipt["sha256"]
        finally:
            _current.reset(current)
            states._evaluation_root.reset(token)


def run_mock(folder: TemporaryDirectory, transport, *, continuation=False):
    if type(folder) is not TemporaryDirectory or not callable(transport):
        raise TypeError("Temporary store and mock required")
    root = Path(folder.name).resolve()
    if not root.is_dir() or root.is_relative_to(pilot.ROOT / "runtime"):
        raise ValueError("Temporary store required")
    name = "wp07f-untouched-mock-v1" if continuation else "wp07f-mock-v1"
    return _Batch(root / name, transport, continuation=continuation).run()


def owner_main():
    continuation = sys.argv[1:] == ["--owner-continuation"]
    if continuation:
        enabled = _CONTINUATION_GRANT and not _OWNER_GRANT
    else:
        enabled = _OWNER_GRANT and not _CONTINUATION_GRANT and sys.argv[1:] == ["--owner-live"]
    if not enabled or not sys.stdin.isatty():
        raise PermissionError("Live evaluation disabled")
    _integrity()
    if continuation:
        _check_continuation()
    phrase = _TWO_CONFIRM if continuation else _CONFIRM
    if (input("Owner-retained sealed manifest SHA-256: ") != (_S2 if continuation else base._RECEIPT)
            or input("Confirm " + phrase + ": ") != phrase):
        raise PermissionError("Cancelled")
    if api.credential_error(os.environ.get("OPENAI_API_KEY")):
        raise PermissionError("Credential preflight failed")
    batch = _Batch(_CONTINUATION if continuation else _LIVE, None, continuation=continuation)
    token = _authorized.set(batch)
    try:
        receipt = batch.run()
    finally:
        _authorized.reset(token)
    print("STOP. Do not repeat. Retain batch SHA-256", receipt)


if __name__ == "__main__":
    owner_main()
