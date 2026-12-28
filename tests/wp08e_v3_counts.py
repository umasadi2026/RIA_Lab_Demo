"""WP08E.5 Option B. Owner-terminal input measurements only."""
from dataclasses import asdict
import getpass
import http.client
import multiprocessing as mp
import sys
from time import monotonic_ns
import warnings

from tests import wp08e_option_b_offline as base, wp08e_preflight as journal
from tests.wp08e_option_b_offline import e, c, p, COUNT, FORMAL
from tests.wp08e_execution import _decode, _file, digest, canonical, require, save

PREP = e.PROJECT / "runtime/wp08_e5_prep_v3"
ACCEPTED = "2e8f953371de3d007feb71ead8266869552b9bb0afe82b3d6ae826aaf813185d"
FILES = ("tests/wp08e_v3_counts.py", "tests/wp08e_v3_execution.py", "tests/unit/test_wp08e_v3.py")


def _prior(folder, pin):
    root = PREP.parent / folder
    raw = _file(root, "inventory.json")
    require(digest(raw) == pin)
    doc = _decode(raw)
    for name, expected in doc.get("evidence", doc.get("logs", {})).items():
        require(digest(_file(root, name)) == expected)
    return doc


def plan():
    accepted = _prior("wp08_e5_option_b_targeted_v1", ACCEPTED)
    safety = _prior("wp08_e5_option_b_safety_v1", accepted["predecessor"])
    original = _prior("wp08_e5_option_b_v3", safety["predecessor"])
    require(canonical(base.plan()) == canonical(accepted["plan"]))
    pins = {**accepted["additional_tests"], **{k:digest(_file(e.PROJECT,k)) for k in FILES}}
    for name, expected in accepted["additional_tests"].items():
        require(digest(_file(e.PROJECT,name)) == expected)
    history = []
    for root, source in ((e.HISTORY,e.BILLING),(e.ROOT,e.SUCCESSOR)):
        grant = _file(root,"grant.json")
        public = _file(source,"supplement_receipt.json")
        require(len(e._files(root)) == 49 and grant == _file(source,"owner.json")
                and digest(public) == _decode(grant)["seal"])
        history.append(dict(grant=digest(grant), seal=digest(public)))
    require(journal.HOST == "api.openai.com" and journal.PATH == "/v1/responses/input_tokens"
            and journal.MODEL == p.MODEL == "gpt-5.4-mini-2026-03-17")
    rows = []
    for n, (packet, prior) in enumerate(zip(accepted["plan"]["packets"],
                                          original["plan"]["packets"], strict=True), 1):
        local = prior.pop("local")[3]  # offline wire length for descriptive delta only
        require(prior == packet and packet["slot"] == n+10)
        rows.append(dict(slot=n, advisory_slot=n+10, experiment=packet["binding"]["experiment"],
                         binding=packet["binding"], catalog=packet["catalog"], schema=packet["schema"],
                         prompt=accepted["plan"]["prompt"], generation=packet["generation"],
                         counting=packet["counting"], local=local))
    # version denotes the existing count journal format. Batch and plan bind V3.
    return dict(version=journal.VERSION, revision="3.0", batch=c.BATCH, rows=rows,
                accepted=ACCEPTED, contract=accepted["plan"], implementation=pins, history=history,
                policy=journal.POLICY, generation_authorized=False, authorized_nanos=0)


def verified(pin):
    raw = _file(PREP, "offline.json")
    proof = _decode(raw)
    manifest = plan()
    require(digest(raw) == pin and proof["passed"] is True and proof["prior"] == 533
            and proof["plan"] == digest(canonical(manifest))
            and _file(PREP,"plan.json") == canonical(manifest)
            and {"focused.txt","regression.txt"} <= proof["logs"].keys())
    for name, value in proof["logs"].items():
        require(digest(_file(PREP,name)) == value)
    return manifest


def bound(row, binding, raw):
    require(asdict(binding) == row["binding"] and binding.experiment == row["experiment"]
            and row["advisory_slot"] == row["slot"]+10)
    body, count, index = c.payloads(binding, raw, c.BATCH, row["advisory_slot"])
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
    return dict(version="3.0",plan=manifest,offline=pin,validation=_decode(_file(PREP,"offline.json")),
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
        key = getpass.getpass("Project key for five free V3 input counts only (hidden): ")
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
