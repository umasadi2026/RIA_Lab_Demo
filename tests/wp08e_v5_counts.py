"""WP08E.5 Option B. Owner-terminal input measurements only."""
from dataclasses import asdict
import getpass
import http.client
import multiprocessing as mp
import sys
from time import monotonic_ns
import warnings

from tests import wp08e_option_b_offline as base, wp08e_preflight as journal
from tests.wp08e_option_b_offline import e, c, p
from tests.wp08e_execution import _decode, _file, digest, canonical, require, save

from tests import wp08e_v4_counts as prior

PREP = e.PROJECT / "runtime/wp08_e5_prep_v5"
COUNT = PREP.parent / "wp08_e5_count_v5"
FORMAL = PREP.parent / "wp08_e5_formal_v5"
BATCH = c.FINAL_BATCH
STOPPED_V3 = prior.STOPPED_V3
STOPPED_V4 = "4b79204dee8c31a8c5b6fb97c26102349833b721712d3d14afdb31521c429223"
INVENTORY_V4 = "c00cfcf741a7415887e74dbf6340be85ad9521c585bc96d982b49d7527f18cd5"
ACCEPTED = "5bac61bef2f36865ecf40cdcafd25b37796ea903abb1305083b272809e1a281e"
FILES = ("tests/wp08e_v5_counts.py", "tests/wp08e_v5_execution.py", "tests/unit/test_wp08e_v5.py")
# Local o200k_base serialized body lengths, never provider measurements.
LOCAL = (1458, 1459, 1423, 1549, 1480)


def history():
    raw = _file(prior.PREP, "inventory.json")
    require(digest(raw) == INVENTORY_V4)
    old = _decode(raw)
    require(canonical(prior.measurements(old["plan"], old["preflight"])) == canonical(old["records"]))
    require(digest(_file(prior.PREP,"offline.json")) == old["offline"])
    for name, pin in old["validation"]["logs"].items():
        require(digest(_file(prior.PREP,name)) == pin)
    _, records = prior.history()
    index = e._inspect(prior.FORMAL, STOPPED_V4)
    grant = _file(prior.FORMAL, "grant.json")
    public = _file(prior.PREP, "supplement_receipt.json")
    require(grant == _file(prior.PREP, "owner.json") and digest(public) == _decode(grant)["seal"]
            and [item["status"] for item in index["slots"]] ==
            ["complete"]*10 + ["rejected"] + ["not_run"]*4)
    records.append(dict(grant=digest(grant), seal=digest(public), observation=STOPPED_V4))
    return old["plan"], records


def plan():
    require(BATCH == "WP08E.5/option-b/5.0/01" and journal.HOST == "api.openai.com"
            and journal.PATH == "/v1/responses/input_tokens"
            and journal.MODEL == p.MODEL == "gpt-5.4-mini-2026-03-17")
    old, records = history()
    pins = {**old["contract"]["implementation"], **old["implementation"]}
    module = "tests/wp08e_option_b.py"
    pins[module] = "715a41ce803842980882bcaba74ca6493140f506898238b9b8516dd7841da8d4"
    pins["tests/unit/test_wp08e_option_b.py"] = "5d3149227648bdcbd8c5cc1d0987c35d8092a771831e81f2f3b7d959a0936173"
    pins["tests/wp08e_option_b_offline.py"] = "cc50bd0d4f114a92dd7f98943afab523f2184d3ebeee7f9638c84ee4b8c33781"
    pins["runtime/reports/WP08_E5_FinalAcceptanceIndependentRecheck_V1.0.md"] = (
        "3df8f8b848f5de4dfe8689714c2798392655e2a49323bc5f1d4d4ddfb4e954df")
    pins["runtime/wp08_e5_final_offline_v1/regression.txt"] = (
        "c096c4e07415ba56cc18c90c56242380ce7986c6fa9e9f07c299d4875813d955")
    for name, pin in pins.items():
        require(digest(_file(e.PROJECT,name)) == pin)
    pins.update({name:digest(_file(e.PROJECT,name)) for name in FILES})
    rows, seen = [], set()
    for slot, b in enumerate(p.formal_plan(), 11):
        raw = p.inputs.read_packet(p.methods._ROOT, p.methods._PIN, b.experiment)
        body, count, catalog = c.payloads(b, raw, BATCH, slot)
        ids = _decode(catalog)["links"]
        require(seen.isdisjoint(ids))
        seen.update(ids)
        spec = canonical(_decode(body)["text"]["format"]["schema"])
        rows.append(dict(slot=slot, binding=asdict(b), catalog=digest(catalog), ids=len(ids),
                         generation=digest(body), counting=digest(count), schema=digest(spec)))
    contract = dict(batch=BATCH, contract="5.0", catalog=c.VERSION, prompt=digest(c.PROMPT.encode()),
                    roots=[r.relative_to(e.PROJECT).as_posix() for r in (PREP, COUNT, FORMAL)],
                    order=p.ORDER, packets=rows, predecessor=INVENTORY_V4, original=e.ORIGINAL,
                    stopped=[r["observation"] for r in records], proposed=e.POLICY, counting=journal.POLICY,
                    implementation=pins, authorized_requests=0, authorized_nanos=0)
    rows = []
    for n,(packet,previous,local) in enumerate(zip(contract["packets"],old["rows"],LOCAL,strict=True),1):
        require(packet["binding"] == previous["binding"] and packet["slot"] == n+10
                and all(packet[k] != previous[k] for k in ("generation","counting","catalog","schema")))
        rows.append(dict(slot=n, advisory_slot=n+10, experiment=packet["binding"]["experiment"],
                         binding=packet["binding"], catalog=packet["catalog"], schema=packet["schema"],
                         prompt=contract["prompt"], generation=packet["generation"],
                         counting=packet["counting"], local=local))
    return dict(version=journal.VERSION, revision="5.0", batch=BATCH, rows=rows,
                accepted=ACCEPTED, contract=contract, implementation=pins, history=records,
                policy=journal.POLICY, generation_authorized=False, authorized_nanos=0)


def verified(pin):
    raw = _file(PREP, "offline.json")
    proof = _decode(raw)
    manifest = plan()
    require(digest(raw) == pin and proof["passed"] is True and proof["prior"] == 577
            and proof["plan"] == digest(canonical(manifest))
            and _file(PREP,"plan.json") == canonical(manifest)
            and {"focused.txt","regression.txt"} <= proof["logs"].keys())
    for name, value in proof["logs"].items():
        require(digest(_file(PREP,name)) == value)
    return manifest


def bound(row, binding, raw):
    require(asdict(binding) == row["binding"] and binding.experiment == row["experiment"]
            and row["advisory_slot"] == row["slot"]+10)
    body, count, index = c.payloads(binding, raw, BATCH, row["advisory_slot"])
    obj = _decode(body)
    require(digest(body) == row["generation"] and digest(count) == row["counting"]
            and digest(index) == row["catalog"] and digest(obj["instructions"].encode()) == row["prompt"]
            and digest(canonical(obj["text"]["format"]["schema"])) == row["schema"])
    return body, count, index


def current(row):
    binding = p.formal_plan()[row["slot"]-1]
    raw = p.inputs.read_packet(p.methods._ROOT, p.methods._PIN, binding.experiment)
    return raw, bound(row, binding, raw)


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
    return dict(version="5.0",plan=manifest,offline=pin,validation=_decode(_file(PREP,"offline.json")),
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
        key = getpass.getpass("Project key for five free V5 input counts only (hidden): ")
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
