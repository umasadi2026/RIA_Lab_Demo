"""D38 one-batch host. No bundled grant. No import-time activity."""
from dataclasses import asdict, dataclass
from pathlib import Path
from time import monotonic_ns, time
from uuid import UUID, uuid4
import getpass
import sys

from tests import wp08e_preparation as p, wp08e_transport as transport, wp08e_citations_v2 as v2
from tests.wp08e_preparation import (advisory, methods, inputs, digest, canonical, _read, _decode,
                                    require, save)

PROJECT = Path(__file__).resolve().parents[1]
PREP = PROJECT / "runtime/wp08_e5_r1"
BILLING = PROJECT / "runtime/wp08_e5_billing_v1"
COUNTS = PROJECT / "runtime/wp08_e5_count_v1"
PREFLIGHT = "d1e1b51810807e68f9e0cd6c364dac7d5b47e6571942153e47c4886052b59312"
PRIOR = "756e7e51995d68487d4ed8c7807a5b744c5f64a3e7a830515c5e4a27e2f1af1c"
BASIS = dict(basis="verified_preflight", receipt=PREFLIGHT)
HISTORY = PROJECT / "runtime/wp08_e5_formal"
SUCCESSOR = PROJECT / "runtime/wp08_e5_prep_v2"
ROOT = PROJECT / "runtime/wp08_e5_formal_v2"
ARCHIVES = {"tests/wp08e_execution.py": "execution.original",
            "tests/wp08e_preflight.py": "preflight.original"}
ORIGINAL = "41341c1064e3d368389bcdeeef18c38ab753919f1c92ffa9bf033b79c9d2ec9f"
POLICY = dict(model=p.MODEL, calls=5, retries=0, timeout_ms=45000, total_ms=225000,
              input_tokens=4000, output_tokens=1200, per_call_nanos=8400000, total_nanos=42000000,
              standard_nanos=[750,75,4500], tier="default", store=False, tools=[], effort="none",
              purpose="WP08E.5 synthetic CLM-001 advisory comparison only")
_ACTIVE = None
_OWNER = None


def _file(root, name):
    return _read(root, Path(name))[0]


def _revision():
    """Historical V1.2 pins only. Active files are pinned separately in the V2 plan."""
    raw = _file(BILLING, "supplement_V1.2.json")
    doc = _decode(raw)
    require(doc["version"] == "1.2" and doc["previous"] == PRIOR and doc["billing"] == BASIS
            and doc["original_seal"] == ORIGINAL and doc["spec"] == p.SPEC
            and doc["policy"] == POLICY and doc["python"] == sys.version
            and doc["order"] == [list(pair) for pair in p.ORDER])
    prior = _file(COUNTS, "supplement_V1.1.json")
    require(digest(prior) == PRIOR)
    old = _decode(prior)
    require(doc["dependencies"] == old["dependencies"] and doc["preflight"] == old["preflight"]
            and doc["settings"] == old["settings"] and doc["versions"] == old["versions"]
            and doc["approval"] == "pending" and doc["generation_authorized"] is False)
    for name, pin in {**old["prior_pins"], **old["validation"]}.items():
        if name == "tests/wp08e_execution.py":
            require(doc["original_host"] == pin == digest(_file(BILLING, "execution.original")))
        else:
            require(doc["pins"][name] == pin)
    for name, pin in doc["pins"].items():
        data = _file(SUCCESSOR, ARCHIVES[name]) if name in ARCHIVES else _file(PROJECT, name)
        require(digest(data) == pin)
    for name, pin in doc["dependencies"].items():
        require(digest(Path(name).read_bytes()) == pin)
    plan = p.formal_plan()
    require(doc["packets"] == [asdict(b) for b in plan]
            and doc["wire"] == _decode(_file(PREP, "supplement.json"))["wire"])
    return digest(raw), plan, doc["wire"]


def _measurements(plan, wire):
    """Reopen the owner-pinned receipt and reconstruct both request digests, without dispatch."""
    from tests import wp08e_preflight as counts
    records = counts.inspect(COUNTS / "attempts", PREFLIGHT)
    require(records["nanos"] == records["generations"] == 0 and len(records["rows"]) == 5
            and len(plan) == len(wire) == 5 and methods._ROOT == PROJECT / "runtime/wp08_e1_v1/inputs")
    measured = []
    for n, (binding, generation, row) in enumerate(zip(plan, wire, records["rows"], strict=True)):
        require(row["slot"] == n+1 and row["experiment"] == binding.experiment == inputs.VARIANTS[n]
                and binding.manifest_sha256 == methods._PIN and row["packet"] == binding.packet_sha256
                and row["generation"] == generation["sha256"] and row["status"] == "verified"
                and type(row["count"]) is int and 0 < row["count"] <= POLICY["input_tokens"])
        body = counts._input(binding, generation)
        counts._check_request(body, row)
        measured.append(row["count"])
    return tuple(measured)


def _grant(raw, approved, supplement, seal, batch, now):
    # approved is supplied only by the local owner through the controlling terminal.
    require(digest(raw) == approved)
    g = _decode(raw)
    require(canonical(g) == raw and type(g["expires"]) is int and g["expires"] > now
            and str(UUID(g["id"])) == g["id"] and g["batch"] == batch
            and g["supplement"] == supplement and g["seal"] == seal
            and g["original"] == ORIGINAL and g["authorized"] is True
            and canonical(g["policy"]) == canonical(POLICY)
            and g["account_standard_global"] is True and g["data_terms_verified"] is True
            and g["snapshot_verified"] is True and g["supplement_accepted"] is True)
    return g


def _bounds(wire, proof):
    # Historical offline control only. Never accepted as authority for this batch.
    require(proof["basis"] == "documented_provider_upper_bound"
            and type(proof["reference"]) is str and proof["reference"].strip()
            and len(wire) == len(proof["extra_max"]) == 5)
    return tuple(p.input_bound(row["counts"], extra)
                 for row, extra in zip(wire, proof["extra_max"]))


def _check_seal(sealed, supplement):
    require(sealed["supplement"] == supplement and sealed["original"] == ORIGINAL
            and sealed["status"] == "SEALED" and type(sealed["receipt_id"]) is str
            and sealed["receipt_id"].strip() and sealed["preflight"] == PREFLIGHT)


def _approval(pin):
    require(_OWNER is not None and pin == _OWNER)
    from tests.wp08e_successor import approval
    return approval(pin)


@dataclass(frozen=True)
class _Slot:
    pin: str
    number: int
    start: str
    batch: str


def _identity(number, binding, plan, start, grant):
    require(type(number) is int and 1 <= number <= 15)
    method, n = p.ORDER[number - 1]
    require(binding == plan[n] and binding.experiment == inputs.VARIANTS[n]
            and binding.manifest_sha256 == methods._PIN and start["binding"] == asdict(binding)
            and start["slot"] == number and start["method"] == method
            and start["grant"] == grant["id"] and start["batch"] == grant["batch"]
            and start["expires"] == grant["expires"] and time() < grant["expires"])
    return method, n


def _fresh(slot, binding, validating=False):
    require(type(slot) is _Slot and slot is _ACTIVE)
    grant, plan, wire, bounds = _approval(slot.pin)
    folder = ROOT / str(slot.number)
    raw = _file(folder, "start.json")
    require(digest(raw) == slot.start and slot.batch == grant["batch"]
            and not (folder/"end.json").exists() and not (ROOT/"seal.json").exists()
            and _file(ROOT, "grant.json") == canonical(grant))
    method, n = _identity(slot.number, binding, plan, _decode(raw), grant)
    if validating:
        require(method == "C" and (folder/"final.bin").is_file() and (folder/"sent.json").is_file())
    require(methods._ROOT == PROJECT / "runtime/wp08_e1_v1/inputs")
    packet = inputs.read_packet(methods._ROOT, methods._PIN, binding.experiment)
    require(digest(v2.request(packet)) == wire[n]["generation"])
    result = advisory._check_packet(binding, packet)
    require(time() < grant["expires"])
    return result


def current(slot, binding, response):
    """Fixed formal reader for both validation reads, with no reader injection."""
    packet = _fresh(slot, binding, validating=True)
    require(_file(ROOT / str(slot.number), "final.bin") == response)
    return packet


def _keep(folder, files, name, raw):
    save(folder/name, raw)
    require(_file(folder, name) == raw)
    files[name] = digest(raw)


def _files(root):
    hashes = {}
    for item in root.iterdir():
        require(not item.is_symlink() and not item.is_junction())
        if item.is_dir():
            require(item.name in {str(x) for x in range(1,16)})
            for name, pin in inputs.inventory(item).items():
                hashes[f"{item.name}/{name}"] = pin
        elif item.name != "seal.json":
            hashes[item.name] = digest(_file(root, item.name))
    return hashes


def _seal(root):
    pins = _files(root)
    grant = _decode(_file(root, "grant.json"))
    slots = []
    stopped = False
    for number, (method, n) in enumerate(p.ORDER, 1):
        folder = root / str(number)
        status = "not_run"
        if folder.exists():
            require(not stopped)
            status = "interrupted"
            if (folder/"end.json").exists():
                start = _file(folder, "start.json")
                meta = _decode(start)
                end = _decode(_file(folder, "end.json"))
                require(meta["slot"] == number and meta["method"] == method
                        and meta["batch"] == grant["batch"] and meta["grant"] == grant["id"]
                        and end["start"] == digest(start))
                for name, pin in end["files"].items():
                    require(pins[f"{number}/{name}"] == pin)
                status = end["status"]
                require(status in {"complete", "rejected", "timeout", "usage_unknown", "limit_failure"})
                if status == "complete":
                    required = {"input.json", "view.json"} if method != "C" else {
                        "input.json","request.json","reservation.json","sent.json","usage.json",
                        "final.bin","citations.json"}
                    require(required <= end["files"].keys()
                            and end["files"]["input.json"] == meta["binding"]["packet_sha256"])
        stopped = status != "complete"
        slots.append(dict(method=method, packet=n+1, slot=number, status=status))
    return canonical(dict(batch=grant["batch"], slots=slots, files=pins, original=ORIGINAL,
                          supplement=grant["supplement"], seal=grant["seal"]))


def inspect(pin):
    """Historical inspection by externally retained digest. No release or replay."""
    return _inspect(ROOT, pin)


def _inspect(root, pin):
    raw = _file(root, "seal.json")
    require(digest(raw) == pin and _seal(root) == raw)
    return _decode(raw)


def freeze():
    """Exclusive closure, including after process loss. Never resumes or repairs."""
    raw = _seal(ROOT)
    save(ROOT / "seal.json", raw)
    pin = digest(raw)
    inspect(pin)
    return pin


def _envelope(body, packet, attempt):
    require(body == v2.request(packet) and attempt)
    return dict(origin="https://api.openai.com", method="POST", path="/v1/responses",
                headers={"Content-Type": "application/json", "X-Client-Request-Id": attempt},
                body_sha256=digest(body), timeout_ms=p.TIMEOUT_MS, retries=0)


def consume(slot, body, attempt):
    """Last gate for the real transport. A durable marker can only be created once."""
    require(type(slot) is _Slot and slot is _ACTIVE and 11 <= slot.number <= 15)
    folder = ROOT / str(slot.number)
    grant, plan, _, measured = _approval(slot.pin)
    n = slot.number - 11
    packet = _fresh(slot, plan[n])
    reservation = _file(folder, "reservation.json")
    require(_decode(_file(folder,"start.json"))["attempt"] == attempt
            and body == v2.request(packet) == _file(folder, "request.json")
            and reservation == canonical(dict(call=n+1, start=slot.start, measured=measured[n],
                receipt=grant["input_proof"]["receipt"], nanos=p.CEILING, exchange=_envelope(body,packet,attempt))))
    marker = canonical(dict(reservation=digest(reservation), utc=p._now()))
    save(folder / "sent.json", marker)
    require(_file(folder,"sent.json") == marker and time() < grant["expires"])
    return grant["expires"]


def _dispatch(slot, binding, packet, folder, files, end, budget, key):
    grant, _, _, measured = _approval(slot.pin)
    receipt = grant["input_proof"]["receipt"]
    n = slot.number - 11
    require(n == budget["calls"] and 0 <= n < 5)
    expected = measured[n]
    require(0 <= budget["spent"] <= budget["reserved"])
    amount = p.reserve(n, budget["reserved"], budget["elapsed"], POLICY["input_tokens"])
    body = v2.request(packet)
    attempt = _decode(_file(folder, "start.json"))["attempt"]
    _keep(folder, files, "request.json", body)
    reservation = canonical(dict(call=n+1, start=slot.start, measured=expected, receipt=receipt, nanos=amount,
                                 exchange=_envelope(body, packet, attempt)))
    _keep(folder, files, "reservation.json", reservation)
    budget["reserved"] += amount
    budget["calls"] += 1
    require(_fresh(slot, binding) == packet and _file(folder,"request.json") == body
            and _file(folder,"reservation.json") == reservation)
    end["status"] = "usage_unknown"
    try:
        reply = transport._once(slot, body, attempt, key)
    finally:
        if (folder/"sent.json").exists():
            files["sent.json"] = digest(_file(folder,"sent.json"))
    budget["elapsed"] += reply.elapsed_ms
    end.update(http_status=reply.http_status, elapsed_ms=reply.elapsed_ms,
               request_id=reply.request_id, response_sha256=digest(reply.body))
    obj = _account(reply, expected, folder, files, end, budget, receipt)
    end["status"] = "rejected"
    answer = transport.final_text(obj)
    _keep(folder, files, "final.bin", answer)
    review = advisory._validate(binding, answer, slot)
    _keep(folder, files, "citations.json", canonical([
        dict(asdict(link), source=link.source.model_dump(mode="json")) for link in review.evidence]))


def _account(reply, expected, folder, files, end, budget, receipt=None):
    """Record uncapped observed usage and cost before checking eligibility to continue."""
    try:
        obj, usage = transport.reconcile(reply)
    except Exception:
        # Unknown billing is never credited as zero. Keep available usage even on an error response.
        data = _decode(reply.body)
        if isinstance(data, dict):
            _keep(folder, files, "usage.json", canonical(dict(usage=data.get("usage"),
                  reported_nanos=data.get("cost_nanos"), cost=None, status="unverified")))
        raise
    a, b, cached = usage["input_tokens"], usage["output_tokens"], usage["cached_tokens"]
    calculated = usage["nanos"]
    reported = obj.get("cost_nanos")
    budget["spent"] += calculated
    end.update(status="limit_failure", cost=calculated)
    _keep(folder, files, "usage.json", canonical(dict(id=obj.get("id"), model=obj["model"],
          tier=obj["service_tier"], usage=obj["usage"], cost=calculated, reported_nanos=reported,
          measured=expected, receipt=receipt)))
    uncached_rate, cached_rate, output_rate = POLICY["standard_nanos"]
    require(obj.get("id") and a == expected and 0 < a <= POLICY["input_tokens"]
            and 0 < b <= POLICY["output_tokens"]
            and calculated == (a-cached)*uncached_rate + cached*cached_rate + b*output_rate
            and ("cost_nanos" not in obj or type(reported) is int and reported == calculated)
            and calculated <= p.CEILING and budget["spent"] <= p.LIMIT
            and reply.elapsed_ms <= p.TIMEOUT_MS and budget["elapsed"] <= p.TOTAL_MS)
    return obj


def _capture(pin, grant, plan, key):
    global _ACTIVE
    require(_approval(pin)[:2] == (grant, plan))
    ROOT.mkdir(mode=0o700)  # Fixed single-use root. Refuse duplicates, even after interruption.
    pins = {}
    _keep(ROOT, pins, "grant.json", canonical(grant))
    budget = dict(calls=0, spent=0, reserved=0, elapsed=0)
    for number, (method, n) in enumerate(p.ORDER, 1):
        require(_files(ROOT) == pins)
        binding = plan[n]
        folder = ROOT / str(number)
        folder.mkdir(mode=0o700)
        start = canonical(dict(slot=number, method=method, batch=grant["batch"], grant=grant["id"],
                               binding=asdict(binding), attempt=str(uuid4()), utc=p._now(),
                               expires=grant["expires"]))
        save(folder / "start.json", start)
        pins[f"{number}/start.json"] = digest(start)
        slot = _Slot(pin, number, digest(start), grant["batch"])
        end = dict(start=slot.start, files={}, status="rejected")
        began = monotonic_ns()
        _ACTIVE = slot
        try:
            packet = _fresh(slot, binding)
            _keep(folder, end["files"], "input.json", packet)
            if method in ("A", "B"):
                view = methods.present(method, binding.experiment)
                methods.verify(view, packet, binding.experiment, binding.packet_sha256)
                _keep(folder, end["files"], "view.json", canonical(dict(
                    asdict(view), assessment=_decode(view.assessment))))
            else:
                _dispatch(slot, binding, packet, folder, end["files"], end, budget, key)
            require(_fresh(slot, binding) == packet)
            end["status"] = "complete"
        except TimeoutError:
            end["status"] = "timeout"
        except Exception as exc:
            end["failure"] = type(exc).__name__
        finally:
            _ACTIVE = None
        end.update(utc=p._now(), duration_ns=monotonic_ns()-began, budget=budget.copy(),
                   fallback=None if end["status"] == "complete" else "current_review_only")
        hashes = dict(end["files"])
        _keep(folder, hashes, "end.json", canonical(end))
        pins.update({f"{number}/{name}": h for name,h in hashes.items()})
        require(_files(ROOT) == pins)
        if end["status"] != "complete":
            break
    return freeze()


def execute():
    """Owner-operated terminal only. No execution on import or without a pinned grant."""
    global _OWNER
    require(not ROOT.exists() and (SUCCESSOR/"owner.json").is_file() and sys.stdin.isatty())
    pin = input("Enter the independently approved owner grant SHA-256: ").strip()
    require(len(pin) == 64 and _OWNER is None)
    _OWNER = pin
    try:
        grant, plan, _, _ = _approval(pin)
        require(not ROOT.exists())
        key = getpass.getpass("Authorized project key (single run only): ")
        require(key and key.isascii() and key.isprintable() and not any(c.isspace() for c in key))
        return _capture(pin, grant, plan, key)
    finally:
        _OWNER = None
        pin = None
