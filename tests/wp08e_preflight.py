"""D38 single-use free input counts. No generation grant, transport or fallback."""
import getpass
import http.client
import multiprocessing as mp
import os
import re
import sys
import warnings
from pathlib import Path
from time import monotonic_ns
from uuid import uuid4

from tests import wp08e_execution as e
from tests.wp08e_preparation import canonical, digest, require, _decode, save, _now, Reply

BASE = "c06ed111b89b9cf2bdb592098f4184f92b11b9a41e14261f1d5a147c3a1799e1"
HOME = e.PROJECT / "runtime/wp08_e5_count_v1"
ROOT = HOME / "attempts"
MODEL = "gpt-5.4-mini-2026-03-17"
PATH = "/v1/responses/input_tokens"
HOST = "api.openai.com"
LIMIT = 5
FIELDS = {"model", "instructions", "input", "text", "reasoning", "tools", "truncation"}
POLICY = dict(endpoint="https://api.openai.com/v1/responses/input_tokens", method="POST",
              model=MODEL, variations=list(e.inputs.VARIANTS), calls=5, per_packet=1, retries=0,
              timeout_ms=45000, generation=0, nanos=0, maximum=4000)
VERSION = "WP08E.5/free-count/1.0"


def payload(packet, wire):
    generation = e.p.request(packet)
    require(digest(generation) == wire and e.p.MODEL == MODEL)
    data = _decode(generation)
    require(set(data) == FIELDS | {"store","service_tier","max_output_tokens"}
            and data["model"] == MODEL and data["input"].encode() == packet
            and data["instructions"] == e.advisory.PROMPT
            and canonical(data["text"]["format"]["schema"]) == e.advisory.SCHEMA
            and data["text"]["format"]["strict"] is True
            and data["reasoning"] == {"effort":"none"} and data["tools"] == []
            and data["truncation"] == "disabled" and data["store"] is False
            and data["service_tier"] == "default" and data["max_output_tokens"] == 1200)
    return canonical({k:data[k] for k in FIELDS})


def _input(binding, wire):
    raw = e.inputs.read_packet(e.methods._ROOT, e.methods._PIN, binding.experiment)
    require(e.advisory._check_packet(binding, raw) == raw)
    return payload(raw, wire["sha256"])


def plan():
    pin, bindings, wire = e._revision()
    require(pin == BASE and len(bindings) == len(wire) == LIMIT
            and tuple(b.experiment for b in bindings) == e.inputs.VARIANTS
            and POLICY["endpoint"] == "https://" + HOST + PATH)
    impl = digest(Path(__file__).read_bytes())
    rows = []
    for n, (b, w) in enumerate(zip(bindings,wire),1):
        body = _input(b,w)
        rows.append(dict(slot=n, experiment=b.experiment, packet=b.packet_sha256,
                         generation=w["sha256"], counting=digest(body), local=w["counts"][3]))
    return dict(version=VERSION, implementation=impl, predecessor=BASE, policy=POLICY, rows=rows)


def _check_request(body, row):
    require(type(body) is bytes and digest(body) == row["counting"])
    data = _decode(body)
    require(set(data) == FIELDS and data["model"] == MODEL)
    packet = data["input"].encode()
    require(digest(packet) == row["packet"] and body == payload(packet,row["generation"]))


def _exchange(connection, path, body, row, attempt, key):
    try:
        require(path == PATH == "/v1/responses/input_tokens" and connection.host == HOST == "api.openai.com")
        _check_request(body,row)
        connection.request("POST",path,body,{"Content-Type":"application/json",
                           "X-Client-Request-Id":attempt,"Authorization":"Bearer "+key})
        r = connection.getresponse()
        return r.status, r.getheader("x-request-id"), r.read(4097)
    finally:
        connection.close()


def _worker(pipe):
    try:
        require(mp.parent_process() is not None)
        body, attempt, key, deadline = pipe.recv()
        manifest = _decode(e._file(ROOT,"plan.json"))
        row, = [r for r in manifest["rows"] if r["counting"] == digest(body)]
        folder = ROOT / str(row["slot"])
        start = _decode(e._file(folder,"start.json"))
        require(start["attempt"] == attempt and start["row"] == row
                and start["plan"] == digest(canonical(manifest))
                and not (folder/"end.json").exists())
        _check_request(body,row)
        save(folder/"dispatch.json",canonical(dict(attempt=attempt,utc=_now(),counting=digest(body))))
        left = (deadline - monotonic_ns()) / 1e9
        require(0 < left <= 45)
        result = _exchange(http.client.HTTPSConnection(HOST, timeout=left), PATH, body,row,attempt,key)
        require(key.encode() not in result[2] and key not in (result[1] or ""))
        pipe.send(result)
    except BaseException:
        pipe.send(None)
    finally:
        pipe.close()


def _count(reply):
    require(reply.http_status == 200 and len(reply.body) <= 4096 and reply.elapsed_ms <= 45000)
    data = _decode(reply.body)
    require(type(data) is dict and set(data) == {"object","input_tokens"}
            and data["object"] == "response.input_tokens" and type(data["input_tokens"]) is int
            and data["input_tokens"] > 0)
    return data["input_tokens"]


def _start(root, manifest, n):
    require(type(n) is int and 1 <= n <= LIMIT and len(manifest["rows"]) == LIMIT
            and manifest["policy"] == POLICY and manifest["version"] == VERSION)
    require(e._file(root,"plan.json") == canonical(manifest) and not (root/"seal.json").exists())
    require({p.name for p in root.iterdir()} == {"plan.json"} | {str(j) for j in range(1,n)})
    previous = _audit(root,manifest)
    require(all(item["status"] == "verified" for item in previous[:n-1]))
    row = manifest["rows"][n-1]
    require(row["slot"] == n and row["experiment"] == e.inputs.VARIANTS[n-1])
    folder = root/str(n)
    folder.mkdir(mode=0o700)
    start = dict(plan=digest(canonical(manifest)),row=row,attempt=str(uuid4()),utc=_now())
    save(folder/"start.json",canonical(start))
    require(e._file(folder,"start.json") == canonical(start))
    return start


def _record(folder, start, reply):
    count = _count(reply)
    require(reply.request_id is None or re.fullmatch(r"[A-Za-z0-9_-]{1,160}", reply.request_id))
    save(folder/"response.json",reply.body)
    return dict(status="verified" if count <= 4000 else "over_limit", count=count,
                request_id=reply.request_id, elapsed_ms=reply.elapsed_ms, http=reply.http_status,
                response=digest(reply.body), start=digest(canonical(start)),utc=_now())


def _audit(root, manifest):
    require(e._file(root,"plan.json") == canonical(manifest))
    stopped = False
    rows = []
    for n,row in enumerate(manifest["rows"],1):
        folder = root/str(n)
        item = dict(row,status="not_run",count=None)
        if folder.exists():
            require(not stopped and folder.resolve(strict=True) == folder and not folder.is_junction())
            files = e.inputs.inventory(folder)
            item.update(status="interrupted",files=files)
            if "start.json" in files:
                start = _decode(e._file(folder,"start.json"))
                require(start["row"] == row and start["plan"] == digest(canonical(manifest)))
                if "dispatch.json" in files:
                    sent = _decode(e._file(folder,"dispatch.json"))
                    require(sent["attempt"] == start["attempt"] and sent["counting"] == row["counting"])
                if "end.json" in files:
                    end = _decode(e._file(folder,"end.json"))
                    require(end["start"] == files["start.json"])
                    status = end["status"]
                    require(status in {"verified","over_limit","failed","timeout","interrupted"})
                    if status in ("verified","over_limit"):
                        require("dispatch.json" in files and end["response"] == files["response.json"])
                        count = _count(Reply(e._file(folder,"response.json"),end["elapsed_ms"],
                                             end["request_id"],end["http"]))
                        require(count == end["count"] and (count <= 4000) == (status == "verified"))
                        item.update(count=count,delta=count-row["local"],margin=4000-count)
                    item.update(status=status)
        stopped = item["status"] != "verified"
        rows.append(item)
    require(len(rows)==LIMIT and {p.name for p in root.iterdir()} - {"seal.json","plan.json"} ==
            {str(row["slot"]) for row in rows if row["status"] != "not_run"})
    return rows


def _index(root,manifest):
    return canonical(dict(plan=digest(canonical(manifest)),rows=_audit(root,manifest),
                          nanos=0,generations=0))


def inspect(root, pin):
    raw = e._file(root,"seal.json")
    require(digest(raw) == pin)
    manifest = _decode(e._file(root,"plan.json"))
    require(raw == _index(root,manifest))
    return _decode(raw)


def _attempt(manifest, n, key):
    require(plan() == manifest)
    b = e.p.formal_plan()[n-1]
    wire = _decode(e._file(e.PREP,"supplement.json"))["wire"][n-1]
    body = _input(b,wire)
    _check_request(body,manifest["rows"][n-1])
    start = _start(ROOT,manifest,n)
    folder = ROOT / str(n)
    began = monotonic_ns()
    reply = None
    try:
        ctx = mp.get_context("spawn")
        host, child = ctx.Pipe()
        worker = ctx.Process(target=_worker,args=(child,),daemon=True)
        reply = e.transport._wait(worker,host,child,body,start["attempt"],key,began,began+45000000000)
        end = _record(folder,start,reply)
    except (Exception,KeyboardInterrupt) as fault:
        kind = "timeout" if isinstance(fault,TimeoutError) else "failed"
        end = dict(status="interrupted" if isinstance(fault,KeyboardInterrupt) else kind,
                   reason=type(fault).__name__, start=digest(canonical(start)),utc=_now(),
                   elapsed_ms=(monotonic_ns()-began)//1000000)
        if reply is not None:
            end.update(http=reply.http_status,response=digest(reply.body))
    save(folder/"end.json",canonical(end))
    require(e._file(folder,"end.json") == canonical(end))
    return end["status"]


def run(pin):
    require(not ROOT.exists() and not e.ROOT.exists())
    manifest = plan()
    require(digest(canonical(manifest)) == pin and e._file(HOME,"plan.json") == canonical(manifest))
    proof = _decode(e._file(HOME,"offline.json"))
    require(proof["plan"] == pin and proof["passed"] is True)
    for name, expected in proof["evidence"].items():
        require(digest(e._file(e.PROJECT,name)) == expected)
    key = os.environ.get("OPENAI_API_KEY")
    if not key:
        if not sys.stdin.isatty():
            print("Secure local terminal entry required. No slot consumed.")
            return
        with warnings.catch_warnings():
            warnings.simplefilter("error",getpass.GetPassWarning)
            key = getpass.getpass("OpenAI key for free counts only (hidden): ")
    require(key and key.isascii() and key.isprintable() and not any(c.isspace() for c in key))
    ROOT.mkdir(mode=0o700)
    save(ROOT/"plan.json",canonical(manifest))
    try:
        for n in range(1,LIMIT+1):
            if _attempt(manifest,n,key) != "verified":
                break
    finally:
        key = None
        raw = _index(ROOT,manifest)
        save(ROOT/"seal.json",raw)
        receipt = digest(raw)
        print("Receipt SHA-256",receipt)
        print([(row["experiment"],row["status"],row["count"]) for row in inspect(ROOT,receipt)["rows"]])


if __name__ == "__main__":
    try:
        cmd, pin = sys.argv[1:]
        if cmd == "--free-counts":
            run(pin)
        elif cmd == "--inspect":
            print([(r["experiment"],r["status"],r["count"]) for r in inspect(ROOT,pin)["rows"]])
        else:
            raise PermissionError()
    except (Exception,KeyboardInterrupt) as error:
        print("STOP. Do not retry.", type(error).__name__)
        raise SystemExit(1) from None
