"""D40 owner terminal. Count only the two frozen inputs. No generation entry point."""
import getpass
import http.client
import multiprocessing as mp
import sys
import warnings
from pathlib import Path
from time import monotonic_ns
from uuid import uuid4

from tests.wp08e_execution import _file
from tests.wp08e_preflight import _record, _count, _decode, _now, canonical, digest, require, save, Reply
from tests.wp08e_transport import _wait

PROJECT = Path(__file__).resolve().parents[1]
HANDOFF = PROJECT / "runtime/wp09_brief_v1/handoff"
PREP = PROJECT / "runtime/wp09c_preflight_v1"
COUNT = PROJECT / "runtime/wp09c_counts_v1"
READY = "f091f8bd-c6e1-4b9e-af6e-5b2f4b71ad60"
REPORT = "runtime/reports/WP09_C_IndependentD40Readiness_V1.0.md"
ANCHOR = "4c85b9b5bfde2f595589b95044198e3dce63075309807c8dc47490082617f964"
RECEIPT = "fa45e41611992f8487afaa5ac1eb66fec8c9b46584087a846da9e69fac80de2a"
MODEL = "gpt-5.4-mini-2026-03-17"
FILES = ("tests/wp09c_preflight.py", "tests/unit/test_wp09c_preflight.py",
         "tests/wp08e_execution.py", "tests/wp08e_inputs.py", "tests/wp08e_preparation.py",
         "tests/wp08e_preflight.py", "tests/wp08e_transport.py", "backend/tools/supplemental_notes.py")


def plan():
    public = _file(PROJECT, REPORT)
    manifest = _file(HANDOFF, "manifest.json")
    require(digest(public) == RECEIPT and READY.encode() in public and digest(manifest) == ANCHOR)
    inventory = _decode(manifest)
    require(len(inventory["files"]) == 9 and len(inventory["references"]) == 14)
    require({p.relative_to(HANDOFF).as_posix() for p in HANDOFF.rglob("*") if p.is_file()}
            == set(inventory["files"]) | {"manifest.json"})
    for path, pin in inventory["references"].items():
        require(digest(_file(PROJECT, path)) == pin)
    files = {}
    for path, spec in inventory["files"].items():
        data = _file(HANDOFF, path)
        require(spec == dict(bytes=len(data), sha256=digest(data)))
        files[path] = data
    for path in ("instruction.txt", "public_protocol.md"):
        require(digest(files[path]).encode() in public)
    rows, wires = [], {}
    for n, (case, parent) in enumerate(zip(inventory["cases"], ("M4","M6"), strict=True), 1):
        prefix = f"pair{n}/"
        facts = files[prefix+"shared.json"]
        packet = files[prefix+"local_packet.json"]
        require(case["parent"] == parent and case["pair"] == prefix and case["order"] == n
                and case["facts_sha256"] == digest(facts) and case["packet_sha256"] == digest(packet)
                and case["local_request_id"] == _decode(packet)["request_id"]
                and case["baseline_sha256"] == digest(files[prefix+"baseline.txt"]))
        body = dict(model=MODEL, instructions=files["instruction.txt"].decode(), input=facts.decode(),
                    text={"format":{"type":"text"}}, reasoning={"effort":"none"}, tools=[], truncation="disabled")
        count = canonical(body)
        future = canonical(dict(body, store=False, max_output_tokens=600, service_tier="default"))
        wires[f"{n}-count.json"] = count
        wires[f"{n}-inactive.json"] = future
        rows.append(dict(case, counting=digest(count), generation=digest(future)))
    return dict(scope="WP09C/1.0", handoff=ANCHOR, readiness=READY, receipt=RECEIPT,
                instruction=digest(files["instruction.txt"]), rows=rows, python=sys.version,
                implementation={k:digest(_file(PROJECT,k)) for k in FILES},
                endpoint="POST https://api.openai.com/v1/responses/input_tokens",
                calls=2, per_packet=1, seconds=45, retries=0, maximum=4000,
                generations=0, nanos=0), wires


def verified(pin):
    proof = _file(PREP,"proof.json")
    require(digest(proof) == pin)
    data = _decode(proof)
    spec, wires = plan()
    require(data["passed"] is True and data["plan"] == digest(canonical(spec))
            and _file(PREP,"plan.json") == canonical(spec)
            and data["log"] == digest(_file(PREP,"regression.txt")))
    for name, body in wires.items():
        require(_file(PREP,name) == body)
    return spec, wires


def inspect_rows(spec):
    require(_file(COUNT,"plan.json") == canonical(spec))
    rows = []
    for n, row in enumerate(spec["rows"],1):
        folder = COUNT / str(n)
        item = dict(row, status="not_run")
        if folder.exists():
            require(all(r["status"]=="verified" for r in rows))
            start = _decode(_file(folder,"start.json"))
            require(start["row"] == row and start["plan"] == digest(canonical(spec)))
            item.update(attempt=start["attempt"],status="interrupted")
            if (folder/"end.json").exists():
                end = _decode(_file(folder,"end.json"))
                require(end["start"] == digest(canonical(start)))
                item.update(status=end["status"])
                if end["status"] in ("verified","over_limit"):
                    sent = _decode(_file(folder,"dispatch.json"))
                    raw = _file(folder,"response.json")
                    require(sent["attempt"] == start["attempt"] and sent["counting"] == row["counting"]
                            and digest(raw) == end["response"])
                    value = _count(Reply(raw,end["elapsed_ms"],end["request_id"],end["http"]))
                    require(value == end["count"] and (value <= 4000) == (end["status"]=="verified"))
                    item.update(count=value)
            item["files"] = {p.name:digest(_file(folder,p.name)) for p in folder.iterdir()}
        rows.append(item)
    return rows


def dispatch(pin,n,body,attempt,key,deadline):
    require(n in (1,2))
    spec,wires = verified(pin)
    folder = COUNT/str(n)
    rows = inspect_rows(spec)
    require(not (COUNT/"seal.json").exists() and body == wires[f"{n}-count.json"]
            and rows[n-1]["status"] == "interrupted" and rows[n-1]["attempt"] == attempt
            and set(rows[n-1]["files"]) == {"start.json"})
    save(folder/"dispatch.json",canonical(dict(attempt=attempt, utc=_now(), counting=digest(body))))
    left = (deadline-monotonic_ns())/1e9
    require(0 < left <= 45)
    conn = http.client.HTTPSConnection("api.openai.com",timeout=left)
    try:
        conn.request("POST","/v1/responses/input_tokens",body,
                     {"Content-Type":"application/json","Authorization":"Bearer "+key,
                      "X-Client-Request-Id":attempt})
        reply = conn.getresponse()
        raw, rid = reply.read(4097), reply.getheader("x-request-id")
        require(key.encode() not in raw and key not in (rid or ""))
        return reply.status,rid,raw
    finally:
        conn.close()


def _worker(pipe,pin,n):
    try:
        require(mp.parent_process() is not None)
        pipe.send(dispatch(pin,n,*pipe.recv()))
    except BaseException:
        pipe.send(None)
    finally:
        pipe.close()


def attempt(pin,n,key):
    spec,wires = verified(pin)
    require(n in (1,2) and {p.name for p in COUNT.iterdir()} == {"plan.json"} | ({"1"} if n==2 else set()))
    require(all(x["status"] == "verified" for x in inspect_rows(spec)[:n-1]))
    folder = COUNT/str(n)
    folder.mkdir(mode=0o700)
    start = dict(attempt=str(uuid4()),row=spec["rows"][n-1],plan=digest(canonical(spec)),utc=_now())
    save(folder/"start.json",canonical(start))
    began = monotonic_ns()
    reply = None
    try:
        ctx = mp.get_context("spawn")
        host,child = ctx.Pipe()
        worker = ctx.Process(target=_worker,args=(child,pin,n),daemon=True)
        reply = _wait(worker,host,child,wires[f"{n}-count.json"],start["attempt"],key,began,began+45000000000)
        end = _record(folder,start,reply)
    except (Exception,KeyboardInterrupt) as error:
        end = dict(status="timeout" if isinstance(error,TimeoutError) else "failed",
                   reason=type(error).__name__,start=digest(canonical(start)),utc=_now(),
                   elapsed_ms=(monotonic_ns()-began)//1000000)
        if reply is not None:
            end.update(http=reply.http_status,response=digest(reply.body))
    save(folder/"end.json",canonical(end))
    require(_file(folder,"end.json")==canonical(end))
    return end["status"]


def run(pin):
    require(sys.stdin.isatty() and not COUNT.exists() and COUNT.parent.resolve(strict=True)==COUNT.parent)
    spec,_ = verified(pin)
    require(input("Confirm approved project, permitted data and free counts only. Type COUNT2: ")=="COUNT2")
    with warnings.catch_warnings():
        warnings.simplefilter("error",getpass.GetPassWarning)
        key = getpass.getpass("Project key for two free counts only (hidden): ")
    require(key and key.isascii() and key.isprintable() and not any(ch.isspace() for ch in key))
    COUNT.mkdir(mode=0o700)
    save(COUNT/"plan.json",canonical(spec))
    try:
        for n in (1,2):
            if attempt(pin,n,key)!="verified":
                break
    finally:
        key = None
        rows = inspect_rows(spec)
        receipt = canonical(dict(proof=pin,plan=digest(canonical(spec)),rows=rows,generations=0,nanos=0))
        save(COUNT/"seal.json",receipt)
        require(_file(COUNT,"seal.json")==receipt)
        print("Receipt SHA-256",digest(receipt))
        print([(r["parent"],r["status"],r.get("count")) for r in rows])
    require(all(r["status"]=="verified" for r in rows))


if __name__=="__main__":
    try:
        require(len(sys.argv)==3 and sys.argv[1]=="--count-only")
        run(sys.argv[2])
    except (Exception,KeyboardInterrupt):
        sys.exit("Stopped. Preserve all evidence. Do not retry.")

