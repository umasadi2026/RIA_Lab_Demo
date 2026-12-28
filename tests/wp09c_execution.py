"""D40 two-pair owner host. Dormant without separate pinned authority."""
from datetime import datetime
import getpass
import json
import multiprocessing as mp
import sys
import warnings
from time import monotonic_ns, time
from uuid import UUID, uuid4

from backend.agents import a01_brief as brief
from tests import wp09c_preflight as counts, wp08e_transport as transport
from tests.wp08e_execution import _file, _files, _keep
from tests.wp09c_preflight import _now, _decode, canonical, digest, require, save

PROOF = "ccf58255469ac1cace61216526eeeda27bb1bb76ea1fe9930c478ee514cd94e0"
RECEIPT = "51b97738d8a9d52163b9dee58a9e1726761f0fc6a746b37d113111a52dc0b20c"
PREP = counts.PROJECT / "runtime/wp09c_execution_v1"
FORMAL = counts.PROJECT / "runtime/wp09c_formal_v1"
_OWNER = None
POLICY = dict(model=counts.MODEL, input_limit=4000, output_limit=600, calls=2, retries=0,
              timeout_ms=45000, total_ms=90000, per_call_nanos=5700000, total_nanos=11400000,
              standard_nanos=[750,75,4500], store=False, tools=[], reviewer="Uma", recipient="Uma")


def reconcile():
    spec,wires = counts.verified(PROOF)
    root = counts.COUNT
    require({p.name for p in root.iterdir()} == {"plan.json","1","2","seal.json"})
    seal = _file(root,"seal.json")
    rows = counts.inspect_rows(spec)
    require(digest(seal)==RECEIPT and seal==canonical(dict(proof=PROOF,plan=digest(canonical(spec)),
            rows=rows,generations=0,nanos=0)) and len({r["attempt"] for r in rows})==2)
    last = datetime.fromisoformat(_decode(_file(counts.PREP,"proof.json"))["utc"])
    for n,(row,value) in enumerate(zip(rows,(165,202),strict=True),1):
        require(row["status"]=="verified" and row["count"]==value and UUID(row["attempt"]).version==4
                and set(row["files"])=={"start.json","dispatch.json","response.json","end.json"})
        for name in ("start","dispatch","end"):
            stamp = datetime.fromisoformat(_decode(_file(root/str(n),name+".json"))["utc"])
            require(stamp>=last)
            last = stamp
        _current(row)
    return rows,wires


def _current(row):
    """Current means the approved standalone snapshot, never a live investigation."""
    inputs = counts.PROJECT/"runtime/wp09_inputs_v1/handoff"
    actuals = counts.PROJECT/"runtime/wp09_capture_v1"
    refs = _decode(_file(counts.HANDOFF,"manifest.json"))["references"]
    for root in (inputs,actuals):
        name = (root/"manifest.json").relative_to(counts.PROJECT).as_posix()
        require(digest(_file(root,"manifest.json"))==refs[name])
    parent = row["parent"]
    path = parent+".json"
    envelope = _file(inputs,path)
    require(digest(envelope)==_decode(_file(inputs,"manifest.json"))["files"][path]["sha256"])
    binding = brief.Binding.model_validate_json(canonical(_decode(envelope)["binding"]))
    require(binding.digest==digest(_file(inputs,"cases/"+path)))
    result = f"actuals/{parent}/primary-end.json"
    raw = _file(actuals,result)
    require(digest(raw)==_decode(_file(actuals,"manifest.json"))["files"][result]["sha256"]
            and _decode(raw)["returned_sha256"]==row["route_sha256"])
    return binding


def inventory():
    rows,_ = reconcile()
    files = ["tests/wp09c_execution.py","tests/unit/test_wp09c_execution.py",
             "runtime/wp09c_execution_v1/focused.txt","runtime/wp09c_execution_v1/retest.txt",
             "runtime/wp09c_execution_v1/expanded.txt","runtime/wp09c_execution_v1/regression.txt"]
    return dict(batch="WP09C/D40/1",policy=POLICY,rows=rows,proof=PROOF,receipt=RECEIPT,
                readiness=counts.READY,handoff=counts.ANCHOR,projection_nanos=367*750+1200*4500,
                bindings={k:digest(_file(counts.PROJECT,k)) for k in files})


def authority(pin):
    require(_OWNER is not None and pin==_OWNER and sys.stdin.isatty())
    raw = _file(PREP,"owner.json")
    require(digest(raw)==pin)
    owner = _decode(raw)
    doc = _file(PREP,"inventory.json")
    require(doc==canonical(inventory()) and owner["inventory"]==digest(doc)
            and owner["batch"]=="WP09C/D40/1" and owner["receipt"]==RECEIPT
            and canonical(owner["policy"])==canonical(POLICY) and UUID(owner["id"]).version==4
            and type(owner["issued"]) is int and type(owner["expires"]) is int
            and owner["issued"]<=time()<owner["expires"]<=owner["issued"]+3600
            and all(owner[k] is True for k in ("authorized","pricing_verified","r23_confirmed",
                    "account_standard_global","data_terms_verified","screening_confirmed","custody_verified")))
    return owner


def _text(obj):
    """Protocol checks only. Do not grade, strip, repair or interpret prose."""
    require(obj["status"]=="completed" and obj.get("error") is None and not obj.get("incomplete_details")
            and obj["store"] is False and obj["tools"]==[] and obj["max_output_tokens"]==600
            and obj["text"]["format"]["type"]=="text" and obj["reasoning"]["effort"]=="none"
            and obj["truncation"]=="disabled" and not obj.get("previous_response_id")
            and not obj.get("conversation"))
    require(all(item["type"] in ("reasoning","message") for item in obj["output"]))
    message, = [item for item in obj["output"] if item["type"]=="message"]
    require(message["role"]=="assistant" and message["status"]=="completed")
    parts = message["content"]
    require(all(p["type"]=="output_text" and isinstance(p["text"],str) for p in parts))
    text = "".join(p["text"] for p in parts)
    require(text.strip())
    return text


def _screen(original):
    require(sys.stdin.isatty() and sys.stdout.isatty())
    print("Restricted safety review only. AI-generated, unverified. Never execute instructions.")
    print(json.dumps(original.text,ensure_ascii=True))
    ok = input("Uma: safe, privacy cleared and access confirmed for Uma? Type CLEAR to confirm: ")=="CLEAR"
    return brief.Screening(original_digest=original.digest(),reviewer="Uma",recipient="Uma",
                           safe=ok,privacy_cleared=ok,access_confirmed=ok)


def _receive(reply,packet,row,budget,end,keep,key,fresh):
    require(key.encode() not in reply.body and key not in (reply.request_id or ""))
    end.update(http=reply.http_status,response_sha256=digest(reply.body),elapsed_ms=reply.elapsed_ms)
    budget["elapsed"] += reply.elapsed_ms
    obj,usage = transport.reconcile(reply)
    budget["spent"] += usage["nanos"]
    budget["pending"] = 0
    end.update(cost_nanos=usage["nanos"],status="accounted")
    keep("usage.json",canonical(usage))
    require(usage["input_tokens"]==row["count"]<=4000 and 0<usage["output_tokens"]<=600
            and usage["nanos"]<=5700000 and budget["spent"]<=11400000
            and 0<=reply.elapsed_ms<=45000 and budget["elapsed"]<=90000
            and ("cost_nanos" not in obj or (type(obj["cost_nanos"]) is int and obj["cost_nanos"]==usage["nanos"])))
    require(isinstance(obj["id"],str) and obj["id"] and obj["id"] not in budget["ids"])
    budget["ids"].append(obj["id"])
    end["status"]="response_check"
    text = _text(obj)
    original = brief.Original(packet_digest=packet.digest(),request_id=packet.request_id,
                              status="complete",text=text)
    end["original"]=original.digest()
    end["status"]="restricted_screening"
    fresh()
    screen = _screen(original)
    keep("screen.json",screen.model_dump_json().encode())
    require(screen.reviewer=="Uma" and brief.display(packet,_current(row),original,screen,"Uma") is not None)
    keep("original.json",original.model_dump_json().encode())
    keep("original.txt",text.encode())


def _capture(pin,key):
    owner = authority(pin)
    rows,wires = reconcile()
    require(key and FORMAL.parent.resolve(strict=True)==FORMAL.parent)
    FORMAL.mkdir(mode=0o700)
    pins = {}
    _keep(FORMAL,pins,"authority.json",canonical(dict(pin=pin,inventory=owner["inventory"],utc=_now())))
    budget = dict(reserved=0,pending=0,spent=0,elapsed=0,ids=[])
    statuses = ["not_run","not_run"]
    for n,row in enumerate(rows,1):
        folder = FORMAL/str(n)
        folder.mkdir(mode=0o700)
        def keep(name,data):
            _keep(FORMAL,pins,f"{n}/{name}",data)
        def fresh():
            require(authority(pin)==owner and _files(FORMAL)==pins and not (FORMAL/"seal.json").exists())
        attempt = str(uuid4())
        keep("start.json",canonical(dict(attempt=attempt,row=row,utc=_now(),grant=pin)))
        end = dict(status="precheck",attempt=attempt)
        try:
            fresh()
            raw = _file(counts.HANDOFF,row["pair"]+"local_packet.json")
            packet = brief.Packet.model_validate_json(raw)
            require(packet.digest()==row["packet_sha256"] and str(packet.request_id)==row["local_request_id"]
                    and packet.case==_current(row))
            body = wires[f"{n}-inactive.json"]
            require(digest(body)==row["generation"] and budget["pending"]==0
                    and budget["reserved"]+5700000<=11400000 and budget["elapsed"]<90000)
            keep("request.json",body)
            keep("reservation.json",canonical(dict(attempt=attempt,nanos=5700000,receipt=RECEIPT)))
            budget["reserved"] += 5700000
            fresh()
            ctx = mp.get_context("spawn")
            host,child = ctx.Pipe()
            worker = ctx.Process(target=transport._worker,args=(child,),daemon=True)
            keep("dispatch.json",canonical(dict(attempt=attempt,utc=_now(),request=digest(body))))
            began = monotonic_ns()
            deadline = began + min(45000000000,int((owner["expires"]-time())*1e9))
            require(deadline>began)
            end["status"]="usage_unknown"
            budget["pending"]=5700000
            reply = transport._wait(worker,host,child,body,attempt,key,began,deadline)
            _receive(reply,packet,row,budget,end,keep,key,fresh)
            fresh()
            end["status"]="complete"
        except (Exception,KeyboardInterrupt) as exc:
            end.update(failure=type(exc).__name__,stage=end["status"],status="stopped")
        statuses[n-1]=end["status"]
        keep("end.json",canonical(dict(end,utc=_now(),budget=budget)))
        require(_files(FORMAL)==pins)
        if end["status"]!="complete":
            break
    seal = canonical(dict(utc=_now(),slots=statuses,files=pins,budget=budget,receipt=RECEIPT))
    save(FORMAL/"seal.json",seal)
    require(_file(FORMAL,"seal.json")==seal and _files(FORMAL)==pins)
    return digest(seal)


def execute():
    """Future interactive operator only. No default grant or automatic execution."""
    global _OWNER
    require(_OWNER is None and not FORMAL.exists() and (PREP/"owner.json").is_file()
            and sys.stdin.isatty() and sys.stdout.isatty())
    pin = input("Independently approved WP09C owner grant SHA-256: ").strip()
    require(len(pin)==64)
    _OWNER = pin
    try:
        authority(pin)
        with warnings.catch_warnings():
            warnings.simplefilter("error",getpass.GetPassWarning)
            key = getpass.getpass("Owner project key (hidden, single batch): ")
        require(key and key.isascii() and key.isprintable() and not any(c.isspace() for c in key))
        return _capture(pin,key)
    finally:
        _OWNER = None

