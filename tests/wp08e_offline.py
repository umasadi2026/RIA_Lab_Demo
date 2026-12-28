"""D38 offline-only slot accounting. No client, credentials, network or live grant."""
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from time import monotonic_ns
from uuid import uuid4

from backend.tools.supplemental_notes import _decode, _read
from tests import wp08e_advisory as advisory
from tests.wp08e_inputs import canonical, digest, require, save

# V1.1 planning arithmetic, integer nanodollars. No money is allocated.
TIMEOUT_MS = 45_000
BUDGET = 0


def cost(input_tokens, output_tokens):
    for count, cap in ((input_tokens, 4000), (output_tokens, 1200)):
        require(type(count) is int and 0 <= count <= cap)
    return 750 * input_tokens + 4500 * output_tokens


CEILING = cost(4000, 1200)


def authorized(input_bound, reserved):
    require(type(reserved) is int and reserved >= 0)
    cost(input_bound, 1200)
    # A hypothetical fit under the proposed cap never constitutes authorization.
    require(reserved + CEILING <= 5 * CEILING)
    return False  # No grant exists in E.3.


@dataclass(frozen=True)
class Receipt:
    slot: int
    attempt: str
    start_hash: str
    end_hash: str | None


@dataclass(frozen=True)
class Outcome:
    receipt: Receipt
    status: str
    candidate: advisory.Review | None = None


def _stamp():
    return datetime.now(UTC).isoformat()


class Offline:
    """Single writer. One exclusive directory per ordered slot in a trusted offline root."""

    def __init__(self, root, plan):
        require(root.resolve(strict=True) == root and not root.is_junction())
        require(type(plan) is tuple and len(plan) == 5 and len({b.experiment for b in plan}) == 5
                and len({b.packet_sha256 for b in plan}) == 5 and len({b.manifest_sha256 for b in plan}) == 1)
        self.root = root
        self.plan = plan
        self.batch = digest(canonical([asdict(b) for b in plan]))
        self.spec = digest(advisory.PROMPT.encode() + advisory.SCHEMA)

    def _folder(self, slot):
        require(type(slot) is int and 1 <= slot <= 5)
        path = self.root / str(slot)
        require(path.resolve() == path and not path.is_junction())
        return path

    def _record(self, slot, name):
        return _read(self._folder(slot), Path(name))[0]

    def _evidence(self, slot, end):
        files = end["files"]
        if end["status"] == "offline_valid":
            require(set(files) == {"request.json", "response.bin"})
        for name, pin in files.items():
            require(name in ("request.json", "response.bin") and digest(self._record(slot, name)) == pin)

    def _history(self, slot):
        reserved = 0
        for prior in range(1, slot):
            start = self._record(prior, "start.json")
            end = _decode(self._record(prior, "end.json"))
            meta = _decode(start)
            require(meta["batch"] == self.batch and meta["slot"] == prior and meta["fixture"] is True
                    and meta["packet"] == self.plan[prior - 1].packet_sha256
                    and meta["spec"] == self.spec and end["start_hash"] == digest(start)
                    and end["status"] == "offline_valid" and end["spec"] == self.spec)
            self._evidence(prior, end)
            reserved += CEILING
        return reserved

    def exercise(self, slot, *, fixture=None, elapsed_ms=0, input_bound=4000, usage_known=True):
        """A fixture is final synthetic test data, never a callback or an execution grant."""
        folder = self._folder(slot)
        require(type(elapsed_ms) is int and elapsed_ms >= 0)
        require(type(usage_known) is bool)
        require(fixture is None or type(fixture) is bytes)
        binding = self.plan[slot - 1]
        # Never exercise a formal slot or consume the accepted experimental variations.
        require(binding.experiment not in advisory.inputs.VARIANTS)
        reserved = self._history(slot)
        require(reserved + CEILING <= 5 * CEILING)
        attempt = str(uuid4())
        start = canonical(dict(batch=self.batch, slot=slot, method="C", attempt=attempt, spec=self.spec,
                               packet=binding.packet_sha256, utc=_stamp(), simulated_ceiling=CEILING,
                               fixture=fixture is not None, calls=0, authorized_nanos=BUDGET))
        folder.mkdir(mode=0o700)  # Exclusive, including after a crash or failed terminal write.
        save(folder / "start.json", start)
        require(self._record(slot, "start.json") == start)
        began = monotonic_ns()
        files = {}
        status = "denied"
        try:
            if authorized(input_bound, reserved):
                raise RuntimeError("No transport in offline validation")
            if fixture is not None:
                status = "rejected"
                prompt, raw, schema = advisory.specification(binding)
                request = canonical(dict(instructions=prompt, data=raw.decode(), schema=_decode(schema)))
                for name, body in (("request.json", request), ("response.bin", fixture)):
                    save(folder / name, body)
                    require(self._record(slot, name) == body)
                    files[name] = digest(body)
                if not usage_known:
                    status = "usage_unknown"
                elif elapsed_ms >= TIMEOUT_MS:
                    status = "timeout"
                else:
                    advisory.validate(binding, fixture)
                    status = "offline_valid"
        except Exception:
            # Fail closed. Never put exception contents or response text into ordinary traces.
            status = "rejected"
        duration = (monotonic_ns() - began) // 1_000_000
        if duration >= TIMEOUT_MS:
            status = "timeout"
        end = canonical(dict(start_hash=digest(start), spec=self.spec, status=status, utc=_stamp(),
                             files=files, duration_ms=duration, simulated_ms=elapsed_ms,
                             calls=0, actual_nanos=0, input_tokens=0, output_tokens=0))
        save(folder / "end.json", end)
        receipt = Receipt(slot, attempt, digest(start), digest(end))
        return self.inspect(receipt)

    def inspect(self, receipt):
        """Trusted receipt from the writer. Inspection never reserves, dispatches or repairs."""
        slot = receipt.slot
        raw = self._record(slot, "start.json")
        start = _decode(raw)
        require(digest(raw) == receipt.start_hash and start["attempt"] == receipt.attempt
                and start["slot"] == slot and start["batch"] == self.batch and start["spec"] == self.spec)
        if receipt.end_hash is None:
            require(not (self._folder(slot) / "end.json").exists())
            return Outcome(receipt, "interrupted")
        terminal = self._record(slot, "end.json")
        require(digest(terminal) == receipt.end_hash)
        end = _decode(terminal)
        require(end["start_hash"] == receipt.start_hash and end["spec"] == self.spec)
        self._evidence(slot, end)
        if end["status"] != "offline_valid":
            return Outcome(receipt, end["status"])
        binding = self.plan[slot - 1]
        answer = self._record(slot, "response.bin")
        require(digest(answer) == end["files"]["response.bin"])
        candidate = advisory.validate(binding, answer)
        return Outcome(receipt, "offline_valid", candidate)
