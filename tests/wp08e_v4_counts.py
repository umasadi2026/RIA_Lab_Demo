"""WP08E.5 Option B. Owner-terminal input measurements only."""
import getpass
import http.client
import multiprocessing as mp
import sys
from time import monotonic_ns
import warnings

from tests import wp08e_option_b_offline as base, wp08e_preflight as journal
from tests.wp08e_option_b_offline import e, c, p
from tests.wp08e_execution import _decode, _file, digest, canonical, require, save

from tests import wp08e_v3_counts as prior

PREP = e.PROJECT / "runtime/wp08_e5_prep_v4"
COUNT = PREP.parent / "wp08_e5_count_v4"
FORMAL = PREP.parent / "wp08_e5_formal_v4"
STOPPED_V3 = "0c96063a7eacc921fa23b95168a8f53b99b7b9ca8427634eafa85ca5c714cb8d"
INVENTORY_V3 = "c20a6ddcf4f5ba48ca4b3f0575ca37a02ef5dcdf9fb8776b51ec9e4f43e35e1f"
ACCEPTED = "de60b6af2814f073f61c4b08346457def58ff985797bf6a6ff87dfe072b69a67"
FILES = ("tests/wp08e_v4_counts.py", "tests/wp08e_v4_execution.py", "tests/unit/test_wp08e_v4.py")
# Local o200k_base serialized body lengths, never provider measurements.
LOCAL = (1438, 1439, 1460, 1396, 1460)


def history():
    raw = _file(prior.PREP, "inventory.json")
    require(digest(raw) == INVENTORY_V3)
    old = _decode(raw)
    require(canonical(prior.measurements(old["plan"], old["preflight"])) == canonical(old["records"]))
    require(digest(_file(prior.PREP,"offline.json")) == old["offline"])
    for name, pin in old["validation"]["logs"].items():
        require(digest(_file(prior.PREP,name)) == pin)
    earlier = _file(e.SUCCESSOR,"inventory.json")
    doc = _decode(earlier)
    require(digest(earlier) == base.INVENTORY_V2 and
            canonical(base.prior.inventory(doc["preflight"],doc["offline"])) == earlier)
    records = []
    for root, source, seal in ((e.HISTORY,e.BILLING,base.prior.STOPPED),
                               (e.ROOT,e.SUCCESSOR,base.STOPPED_V2),
                               (base.FORMAL,prior.PREP,STOPPED_V3)):
        index = e._inspect(root,seal)
        grant = _file(root,"grant.json")
        public = _file(source,"supplement_receipt.json")
        require(grant == _file(source,"owner.json") and digest(public) == _decode(grant)["seal"]
                and [item["status"] for item in index["slots"]] ==
                ["complete"]*10 + ["rejected"] + ["not_run"]*4)
        records.append(dict(grant=digest(grant), seal=digest(public), observation=seal))
    return old["plan"], records


def plan():
    require(c.BATCH == "WP08E.5/option-b/4.0/01" and journal.HOST == "api.openai.com"
            and journal.PATH == "/v1/responses/input_tokens"
            and journal.MODEL == p.MODEL == "gpt-5.4-mini-2026-03-17")
    old, records = history()
    pins = {**old["contract"]["implementation"], **old["implementation"]}
    module = "tests/wp08e_option_b.py"
    source = _file(e.PROJECT,module)
    require(digest(source.replace(c.BATCH.encode(),old["batch"].encode())) == ACCEPTED)
    pins[module] = digest(source)
    pins["tests/unit/test_wp08e_option_b.py"] = "5df9a55bcc5feea44ace08f988dd702ce7ed11de0887ca7ae101ed77669e7f38"
    pins["runtime/reports/WP08_E5_IndependentTargetedReductionRecheck_V1.0.md"] = (
        "dbd010b1e1d7265aea827dab19a61af299fac6461f9d05533f83913a01517333")
    pins["runtime/wp08_e5_reduction_safety_v1/regression.txt"] = (
        "93d447b44ecda4d534037d077681ce31ee2c59135084ed1584efb9aea06d2523")
    for name, pin in pins.items():
        require(digest(_file(e.PROJECT,name)) == pin)
    pins.update({name:digest(_file(e.PROJECT,name)) for name in FILES})
    contract = base.plan()
    require(contract["batch"] == c.BATCH and contract["prompt"] != old["contract"]["prompt"])
    contract.update(contract="4.0", predecessor=INVENTORY_V3,
                    roots=[r.relative_to(e.PROJECT).as_posix() for r in (PREP,COUNT,FORMAL)],
                    stopped=[r["observation"] for r in records])
    rows = []
    for n,(packet,previous,local) in enumerate(zip(contract["packets"],old["rows"],LOCAL,strict=True),1):
        require(packet["binding"] == previous["binding"] and packet["slot"] == n+10
                and all(packet[k] != previous[k] for k in ("generation","counting","catalog","schema")))
        rows.append(dict(slot=n, advisory_slot=n+10, experiment=packet["binding"]["experiment"],
                         binding=packet["binding"], catalog=packet["catalog"], schema=packet["schema"],
                         prompt=contract["prompt"], generation=packet["generation"],
                         counting=packet["counting"], local=local))
    return dict(version=journal.VERSION, revision="4.0", batch=c.BATCH, rows=rows,
                accepted=ACCEPTED, contract=contract, implementation=pins, history=records,
                policy=journal.POLICY, generation_authorized=False, authorized_nanos=0)


def verified(pin):
    raw = _file(PREP, "offline.json")
    proof = _decode(raw)
    manifest = plan()
    require(digest(raw) == pin and proof["passed"] is True and proof["prior"] == 554
            and proof["plan"] == digest(canonical(manifest))
            and _file(PREP,"plan.json") == canonical(manifest)
            and {"focused.txt","regression.txt"} <= proof["logs"].keys())
    for name, value in proof["logs"].items():
        require(digest(_file(PREP,name)) == value)
    return manifest


# Identical row verification with the active Option B batch namespace.
bound = prior.bound
current = prior.current


def _worker(pipe, pin, n):
    try:
        require(mp.parent_process() is not None and 1 <= n <= 5)
        body, attempt, key, deadline = pipe.recv()
        manifest = verified(pin)
        require(_file(COUNT,"plan.json") == canonical(manifest) and not FORMAL.exists()
                and not (COUNT/"seal.json").exists())
        row = manifest["rows"][n-1]
        folder = COUNT / str(n)
        start = _decode(_file(folder,"start.json"))
        require(start["attempt"] == attempt and start["row"] == row
                and start["plan"] == digest(canonical(manifest))
                and not (folder/"end.json").exists() and body == current(row)[1][1])
        save(folder/"dispatch.json", canonical(dict(attempt=attempt, utc=p._now(), counting=digest(body))))
        left = (deadline-monotonic_ns())/1e9
        require(0 < left <= 45)
        connection = http.client.HTTPSConnection(journal.HOST, timeout=left)
        try:
            connection.request("POST", journal.PATH, body, {"Content-Type":"application/json",
                               "Authorization":"Bearer "+key, "X-Client-Request-Id":attempt})
            response = connection.getresponse()
            rid, raw = response.getheader("x-request-id"), response.read(4097)
            require(key.encode() not in raw and key not in (rid or ""))
            pipe.send((response.status,rid,raw))
        finally:
            connection.close()
    except BaseException:
        pipe.send(None)
    finally:
        pipe.close()


def _attempt(manifest, pin, n, key):
    require(not FORMAL.exists() and verified(pin) == manifest)
    body = current(manifest["rows"][n-1])[1][1]
    start = journal._start(COUNT,manifest,n)
    folder = COUNT / str(n)
    began = monotonic_ns()
    reply = None
    try:
        ctx = mp.get_context("spawn")
        host, child = ctx.Pipe()
        worker = ctx.Process(target=_worker,args=(child,pin,n),daemon=True)
        reply = e.transport._wait(worker,host,child,body,start["attempt"],key,began,began+45000000000)
        end = journal._record(folder,start,reply)
    except (Exception,KeyboardInterrupt) as fault:
        status = "timeout" if isinstance(fault,TimeoutError) else "failed"
        end = dict(status="interrupted" if isinstance(fault,KeyboardInterrupt) else status,
                   reason=type(fault).__name__, start=digest(canonical(start)),utc=p._now(),
                   elapsed_ms=(monotonic_ns()-began)//1000000)
        if reply is not None:
            end.update(http=reply.http_status,response=digest(reply.body))
    save(folder/"end.json",canonical(end))
    require(_file(folder,"end.json") == canonical(end))
    return end["status"]


def measurements(manifest, receipt):
    require(_file(COUNT,"plan.json") == canonical(manifest))
    records = journal.inspect(COUNT,receipt)
    require(records["generations"] == records["nanos"] == 0)
    attempts = set()
    for row, actual in zip(manifest["rows"],records["rows"],strict=True):
        require(all(actual[k] == v for k,v in row.items()) and actual["status"] == "verified"
                and set(actual["files"]) == {"start.json","dispatch.json","response.json","end.json"}
                and type(actual["count"]) is int and 0 < actual["count"] <= 4000)
        attempts.add(_decode(_file(COUNT/str(row["slot"]),"start.json"))["attempt"])
    require(len(attempts) == 5)
    return records


def inventory(pin,receipt):
    manifest = verified(pin)
    records = measurements(manifest,receipt)
    prior = _decode(_file(e.SUCCESSOR,"inventory.json"))
    require(digest(_file(e.SUCCESSOR,"inventory.json")) == base.INVENTORY_V2)
    return dict(version="4.0",plan=manifest,offline=pin,validation=_decode(_file(PREP,"offline.json")),
                historical_pins=prior["historical_pins"],dependencies=prior["dependencies"],
                versions=prior["versions"],python=prior["python"],archives=prior["archives"],
                preflight=receipt,records=records,generation_authorized=False,authorized_nanos=0,
                projected_nanos=sum(r["count"] for r in records["rows"])*750 + 6000*4500)


def run(pin):
    require(sys.stdin.isatty() and not COUNT.exists() and not FORMAL.exists()
            and not (PREP/"inventory.json").exists() and not (PREP/"owner.json").exists())
    manifest = verified(pin)
    with warnings.catch_warnings():
        warnings.simplefilter("error",getpass.GetPassWarning)
        key = getpass.getpass("Project key for five free V4 input counts only (hidden): ")
    require(key and key.isascii() and key.isprintable() and not any(ch.isspace() for ch in key))
    COUNT.mkdir(mode=0o700)
    save(COUNT/"plan.json",canonical(manifest))
    try:
        for n in range(1,6):
            if _attempt(manifest,pin,n,key) != "verified":
                break
    finally:
        key = None
        raw = journal._index(COUNT,manifest)
        save(COUNT/"seal.json",raw)
        receipt = digest(raw)
        print("Receipt SHA-256",receipt)
        print([(r["experiment"],r["status"],r["count"]) for r in journal.inspect(COUNT,receipt)["rows"]])
    result = canonical(inventory(pin,receipt))
    save(PREP/"inventory.json",result)
    require(_file(PREP,"inventory.json") == result)
    print("Inventory SHA-256",digest(result))


if __name__ == "__main__":
    try:
        command, proof = sys.argv[1:]
        require(command == "--free-counts")
        run(proof)
    except (Exception,KeyboardInterrupt) as fault:
        print("STOP. Do not retry.", type(fault).__name__)
        raise SystemExit(1) from None
