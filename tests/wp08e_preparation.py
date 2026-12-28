"""D38 preparation. No live grant, credential reader or formal execution entry point."""
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from time import monotonic_ns
from uuid import uuid4

from backend.tools.supplemental_notes import _decode, _read
from tests import wp08e_advisory as advisory, wp08e_methods as methods, wp08e_inputs as inputs
from tests.wp08e_inputs import canonical, digest, require, save
from tests.wp08e_offline import CEILING, TIMEOUT_MS, cost

MODEL = "gpt-5.4-mini-2026-03-17"
LIMIT = 5 * CEILING
TOTAL_MS = 5 * TIMEOUT_MS
SPEC = digest(advisory.PROMPT.encode() + advisory.SCHEMA)
RECEIPT = "83fd61cfcf6718c88ee73a3e1d88454cda3b3ef49659ac03df85739f2ff020d4"
ORDER = tuple((method, n) for n in range(5) for method in "AB") + tuple(("C", n) for n in range(5))
AUTHORIZED_NANOS = 0


def request(packet):
    return canonical(dict(model=MODEL, instructions=advisory.PROMPT, input=packet.decode("utf8"),
                          text=dict(format=dict(type="json_schema", name="advisory",
                                                strict=True, schema=_decode(advisory.SCHEMA))),
                          reasoning=dict(effort="none"), store=False, tools=[], max_output_tokens=1200,
                          service_tier="default", truncation="disabled"))


def measure(packet, encoder):
    """Count all wire bytes plus separate content fields. No provider overhead assumed proven."""
    require(encoder.name == "o200k_base")
    blobs = (advisory.PROMPT.encode(), advisory.SCHEMA, packet, request(packet))
    counts = []
    for blob in blobs:
        tokens = encoder.encode_ordinary(blob.decode())
        require(encoder.decode_bytes(tokens) == blob)
        counts.append(len(tokens))
    return counts


def input_bound(counts, extra_max):
    # A trustworthy bound for server formatting is independently required.
    require(len(counts) == 4 and all(type(n) is int and n > 0 for n in counts))
    require(type(extra_max) is int and extra_max >= 0)
    bound = max(sum(counts[:3]), counts[3]) + extra_max
    cost(bound, 1200)
    return bound


def formal_plan():
    """Verify the accepted read-only plan. Never invoke a method."""
    report = methods._ROOT.parents[1] / "reports/WP08_E4_AggregateReadiness_V1.1.md"
    require(digest(report.read_bytes()) == RECEIPT)
    manifest = (methods._ROOT / "manifest.json").read_bytes()
    require(digest(manifest) == methods._PIN)
    entries = _decode(manifest)["packets"]
    return tuple(advisory.Binding(exp, entries[exp]["files"]["input.json"], methods._PIN)
                 for exp in inputs.VARIANTS)


@dataclass(frozen=True)
class Simulation:
    batch: str
    expires: int
    model: str = MODEL
    account_ok: bool = False
    maximum: int = LIMIT
    retries: int = 0


def _check(plan, ticket, batch):
    if (type(ticket) is not Simulation or ticket.batch != batch or ticket.model != MODEL
            or ticket.account_ok is not True or type(ticket.expires) is not int
            or ticket.expires <= datetime.now(UTC).timestamp()
            or type(ticket.maximum) is not int or ticket.maximum != LIMIT
            or type(ticket.retries) is not int or ticket.retries != 0
            or any(b.experiment in inputs.VARIANTS for b in plan)):
        raise PermissionError("No execution authority")


def reserve(calls, nanos, elapsed, bound):
    require(all(type(v) is int and v >= 0 for v in (calls, nanos, elapsed, bound)))
    require(0 < bound <= 4000 and calls < 5 and nanos == calls * CEILING
            and nanos + CEILING <= LIMIT and elapsed + TIMEOUT_MS <= TOTAL_MS)
    return CEILING


@dataclass(frozen=True)
class Reply:
    """Only offline Responses fixtures. No caller-supplied network callback."""
    body: bytes
    elapsed_ms: int
    request_id: str
    http_status: int = 200


def _envelope(body, packet, attempt):
    require(body == request(packet) and attempt)
    return dict(origin="https://api.openai.com", method="POST", path="/v1/responses",
                headers={"Content-Type": "application/json", "X-Client-Request-Id": attempt},
                body_sha256=digest(body), timeout_ms=TIMEOUT_MS, retries=0)


def _post(body, packet, reply, attempt):
    """One Responses exchange. The only available transport is a fixed offline reply."""
    _envelope(body, packet, attempt)
    if type(reply) is not Reply:
        raise PermissionError("Live dispatch disabled")
    require(type(reply.body) is bytes and type(reply.elapsed_ms) is int and reply.elapsed_ms >= 0)
    return reply


def _final(response):
    require(response["model"] == MODEL and response["service_tier"] == "default"
            and response["status"] == "completed" and response.get("error") is None
            and not response.get("incomplete_details"))
    message, = response["output"]
    require(message["type"] == "message" and message["role"] == "assistant"
            and message["status"] == "completed")
    part, = message["content"]
    require(part["type"] == "output_text" and type(part["text"]) is str)
    return part["text"].encode()


def _now():
    return datetime.now(UTC).isoformat()


class Batch:
    """Single trusted root and writer. Only generic fixtures may enter the run loop."""

    def __init__(self, root, plan):
        require(root.resolve(strict=True) == root and not root.is_junction())
        require(type(plan) is tuple and len(plan) == 5 and len({b.experiment for b in plan}) == 5
                and len({b.packet_sha256 for b in plan}) == 5
                and all(b.manifest_sha256 == methods._PIN for b in plan))
        self.root, self.plan = root, plan
        self.batch = digest(canonical(dict(inputs=[asdict(b) for b in plan], order=ORDER,
                                           model=MODEL, spec=SPEC, receipt=RECEIPT, simulated=True)))

    def _packet(self, binding):
        return advisory._current(binding)

    def simulate(self, ticket=None, *, replies=(), bounds=()):
        _check(self.plan, ticket, self.batch)
        require(len(replies) == len(bounds) == 5 and all(type(r) is Reply for r in replies))
        for bound in bounds:
            reserve(0, 0, 0, bound)
        # Never resume a partially written batch or reallocate a consumed slot.
        header = canonical(dict(batch=self.batch, ticket=asdict(ticket), plan=[asdict(b) for b in self.plan],
                                bounds=bounds, actual_calls=0, actual_nanos=AUTHORIZED_NANOS))
        save(self.root / "batch.json", header)
        pins = {"batch.json": digest(header)}
        calls = reserved = elapsed = 0
        for number, (method, n) in enumerate(ORDER, 1):
            binding = self.plan[n]
            _check(self.plan, ticket, self.batch)
            if method == "C":
                require(_decode(self._index())["files"] == pins)
            folder = self.root / str(number)
            folder.mkdir(mode=0o700)
            start = canonical(dict(slot=number, method=method, attempt=str(uuid4()), utc=_now(),
                                   binding=asdict(binding), batch=self.batch))
            save(folder / "start.json", start)
            require(_read(folder, Path("start.json"))[0] == start)
            end = dict(start=digest(start), status="rejected", files={}, simulated_nanos=None)
            def keep(name, blob):
                save(folder / name, blob)
                require(_read(folder, Path(name))[0] == blob)
                end["files"][name] = digest(blob)
            began = monotonic_ns()
            try:
                packet = self._packet(binding)
                keep("input.json", packet)
                if method != "C":
                    view = methods._render(method, packet, binding.experiment, binding.packet_sha256)
                    keep("view.json", canonical(dict(fields=asdict(view.fields), rules=view.rules,
                                                     assessment=_decode(view.assessment), method=method)))
                else:
                    body = request(packet)
                    keep("request.json", body)
                    amount = reserve(calls, reserved, elapsed, bounds[n])
                    keep("reservation.json", canonical(dict(call=calls + 1, nanos=amount,
                         bound=bounds[n], request=digest(body), start=digest(start),
                         exchange=_envelope(body, packet, _decode(start)["attempt"]))))
                    calls += 1
                    reserved += amount
                    _check(self.plan, ticket, self.batch)
                    require(self._packet(binding) == packet)
                    sent = monotonic_ns()
                    result = _post(body, packet, replies[n], _decode(start)["attempt"])
                    require(monotonic_ns() - sent < TIMEOUT_MS * 1_000_000)
                    elapsed += result.elapsed_ms
                    end.update(simulated_ms=result.elapsed_ms, http_status=result.http_status)
                    if result.elapsed_ms >= TIMEOUT_MS or elapsed > TOTAL_MS:
                        end["status"] = "timeout"
                        raise TimeoutError()
                    if result.request_id:
                        end["request_id_sha256"] = digest(result.request_id.encode())
                    require(result.http_status == 200 and len(result.body) <= 262144)
                    end["status"] = "usage_unknown"
                    response = _decode(result.body)
                    usage = response["usage"]
                    a, b = usage["input_tokens"], usage["output_tokens"]
                    keep("metadata.json", canonical(dict(request_id=result.request_id, id=response["id"],
                         model=response["model"], tier=response["service_tier"], usage=usage)))
                    charge = cost(a, b)
                    require(0 < a <= bounds[n] and b > 0 and type(usage["total_tokens"]) is int
                            and usage["total_tokens"] == a + b)
                    end.update(simulated_nanos=charge, input_tokens=a, output_tokens=b, status="rejected")
                    answer = _final(response)
                    keep("final.bin", answer)
                    verified = advisory.validate(binding, answer)
                    keep("citations.json", canonical([
                        dict(asdict(link), source=link.source.model_dump(mode="json"))
                        for link in verified.evidence]))
                require(self._packet(binding) == packet)
                end["status"] = "complete"
            except Exception:
                # Preserve failure without exception text, hidden reasoning or fallback credit.
                pass
            end.update(utc=_now(), duration_ns=monotonic_ns() - began,
                       fallback="current_review_only" if end["status"] != "complete" else None)
            terminal = canonical(end)
            save(folder / "end.json", terminal)
            pins[f"{number}/start.json"] = digest(start)
            pins[f"{number}/end.json"] = digest(terminal)
            pins.update({f"{number}/{k}": v for k, v in end["files"].items()})
            require(_read(folder, Path("end.json"))[0] == terminal)
            if end["status"] != "complete":
                break
        return self.freeze(pins)

    def _index(self):
        files = {}
        batch = _read(self.root, Path("batch.json"))[0]
        require(_decode(batch)["batch"] == self.batch)
        files["batch.json"] = digest(batch)
        statuses = []
        stopped = False
        for number, (method, n) in enumerate(ORDER, 1):
            folder = self.root / str(number)
            if not folder.exists():
                statuses.append("not_run")
                stopped = True
                continue
            require(not stopped and folder.resolve(strict=True) == folder and not folder.is_junction())
            pins = inputs.inventory(folder)
            files.update({f"{number}/{k}": v for k, v in pins.items()})
            if "end.json" not in pins:
                statuses.append("interrupted")
                stopped = True
                continue
            start = _decode(_read(folder, Path("start.json"))[0])
            end = _decode(_read(folder, Path("end.json"))[0])
            require(start["slot"] == number and start["method"] == method and start["batch"] == self.batch
                    and start["binding"] == asdict(self.plan[n]) and end["start"] == pins["start.json"]
                    and pins == dict(end["files"], **{"start.json": end["start"], "end.json": pins["end.json"]}))
            if end["status"] == "complete":
                require(pins["input.json"] == self.plan[n].packet_sha256)
                require(("view.json" in pins) if method != "C" else
                        {"request.json", "reservation.json", "final.bin", "metadata.json",
                         "citations.json"} <= pins.keys())
            statuses.append(end["status"])
            stopped = end["status"] != "complete"
        require({p.name for p in self.root.iterdir()} - {"batch.json", "seal.json"} ==
                {str(n) for n, s in enumerate(statuses, 1) if s != "not_run"})
        return canonical(dict(batch=self.batch, slots=statuses, files=files, simulated=True))

    def freeze(self, expected=None):
        index = self._index()
        if expected is not None:
            require(_decode(index)["files"] == expected)
        save(self.root / "seal.json", index)
        pin = digest(index)
        self.inspect(pin)
        return pin

    def inspect(self, pin):
        index = _read(self.root, Path("seal.json"))[0]
        require(digest(index) == pin and self._index() == index)
        return _decode(index)

    @classmethod
    def reopen(cls, root, pin):
        index = _read(root, Path("seal.json"))[0]
        require(digest(index) == pin)
        header = _read(root, Path("batch.json"))[0]
        require(digest(header) == _decode(index)["files"]["batch.json"])
        plan = tuple(advisory.Binding(**row) for row in _decode(header)["plan"])
        return cls(root, plan).inspect(pin)
