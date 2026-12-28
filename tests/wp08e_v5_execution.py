"""V5 fixed host bindings. No generation entry point or owner grant in this milestone."""
from dataclasses import asdict
import multiprocessing as mp
import re
from time import time, monotonic_ns
from uuid import uuid4

from tests import wp08e_v5_counts as v
from tests.wp08e_v5_counts import PREP, FORMAL, base, c, p, e
from tests.wp08e_execution import _file, _decode, _keep, canonical, digest, require, save

_OWNER = None


def check_seal(record, supplement, receipt):
    previous = [_decode(_file(root,"supplement_receipt.json")) for root in (e.BILLING,e.SUCCESSOR,v.prior.prior.PREP,v.prior.PREP)]
    require(record["status"] == "SEALED" and record["batch_id"] == v.BATCH
            and record["original"] == e.ORIGINAL and record["supplement"] == supplement
            and record["preflight"] == receipt and record["stopped"] == [base.prior.STOPPED,base.STOPPED_V2,v.STOPPED_V3,v.STOPPED_V4]
            and isinstance(record["receipt_id"],str) and record["receipt_id"].strip()
            and record["addendum"] != record["masking"])
    for old in previous:
        require(record["receipt_id"] != old["receipt_id"] and receipt != old["preflight"]
                and supplement != old["supplement"])
    for name in ("addendum","masking"):
        value = record[name]
        require(re.fullmatch("[0-9a-f]{64}",value) and value != "0"*64
                and all(value not in old.values() for old in previous))


def approval(pin):
    require(_OWNER is not None and pin == _OWNER)
    raw = _file(PREP,"inventory.json")
    doc = _decode(raw)
    receipt = doc["preflight"]
    require(raw == canonical(v.inventory(doc["offline"],receipt)))
    public = _file(PREP,"supplement_receipt.json")
    check_seal(_decode(public),digest(raw),receipt)
    batch = digest(canonical(dict(batch_id=v.BATCH, supplement=digest(raw),
                                  receipt=digest(public), policy=e.POLICY)))
    grant = e._grant(_file(PREP,"owner.json"),pin,digest(raw),digest(public),batch,time())
    require(grant["r23_confirmed"] is True and grant["pricing_verified"] is True
            and grant["input_proof"] == dict(basis="verified_preflight",receipt=receipt)
            and all(grant["id"] != _decode(_file(r,"grant.json"))["id"] for r in (e.HISTORY,e.ROOT,base.FORMAL,v.prior.FORMAL)))
    return grant,p.formal_plan(),doc["records"]["rows"]


def _fresh(pin, grant, slot, start, binding, row):
    folder = FORMAL / str(slot)
    require(not (folder/"end.json").exists() and not (FORMAL/"seal.json").exists()
            and _file(FORMAL,"grant.json") == canonical(grant)
            and _file(folder,"start.json") == canonical(start))
    method,n = e._identity(slot,binding,p.formal_plan(),start,grant)
    require(digest(canonical(grant)) == pin and row["slot"] == n+1 and row["status"] == "verified")
    raw, bound = v.current(row)
    require(time() < grant["expires"])
    return raw,bound


def _dispatch(pin, folder, start, grant, row, expected, end, budget, key):
    verified, bindings, rows = approval(pin)
    slot = start["slot"]
    require(11 <= slot <= 15 and folder == FORMAL / str(slot) and grant == verified
            and rows[slot-11] == row and start["method"] == "C")
    def fresh():
        return _fresh(pin,grant,slot,start,bindings[slot-11],row)
    packet,(body,_,index) = expected
    files = end["files"]
    attempt = start["attempt"]
    receipt = grant["input_proof"]["receipt"]
    n = budget["calls"]
    require(row["slot"] == n+1 and 0 <= budget["spent"] <= budget["reserved"])
    amount = p.reserve(n,budget["reserved"],budget["elapsed"],e.POLICY["input_tokens"])
    _keep(folder,files,"catalog.json",index)
    _keep(folder,files,"request.json",body)
    exchange = dict(origin="https://api.openai.com",method="POST",path="/v1/responses",
                    headers={"Content-Type":"application/json","X-Client-Request-Id":attempt},
                    body_sha256=digest(body),timeout_ms=p.TIMEOUT_MS,retries=0)
    reservation = canonical(dict(call=n+1,start=end["start"],measured=row["count"],receipt=receipt,
                                 catalog=digest(index),nanos=amount,exchange=exchange))
    _keep(folder,files,"reservation.json",reservation)
    budget["calls"] += 1
    budget["reserved"] += amount
    require(fresh() == expected and all(digest(_file(folder,k)) == h for k,h in files.items()))
    _keep(folder,files,"sent.json",canonical(dict(reservation=digest(reservation),utc=p._now())))
    end["status"] = "usage_unknown"
    began = monotonic_ns()
    deadline = began + min(p.TIMEOUT_MS*1000000,int((grant["expires"]-time())*1e9))
    require(deadline > began)
    ctx = mp.get_context("spawn")
    host, child = ctx.Pipe()
    worker = ctx.Process(target=e.transport._worker,args=(child,),daemon=True)
    reply = e.transport._wait(worker,host,child,body,attempt,key,began,deadline)
    budget["elapsed"] += reply.elapsed_ms
    end.update(http_status=reply.http_status,elapsed_ms=reply.elapsed_ms,
               request_id=reply.request_id,response_sha256=digest(reply.body))
    obj = e._account(reply,row["count"],folder,files,end,budget,receipt)
    end["status"] = "rejected"
    answer = e.transport.final_text(obj)
    _keep(folder,files,"final.bin",answer)
    require(fresh() == expected and _file(folder,"final.bin") == answer)
    end["coverage"] = {}
    result, links = c.resolve(answer, _decode(index), coverage=end["coverage"])
    _keep(folder,files,"citations.json",canonical(links))
    require(fresh() == expected and all(digest(_file(folder,k)) == h for k,h in files.items()))
    return c.panel(packet,result,links)


def freeze():
    raw = e._seal(FORMAL)
    save(FORMAL/"seal.json",raw)
    pin = digest(raw)
    inspect(pin)
    return pin


def inspect(pin):
    return e._inspect(FORMAL,pin)


def _capture(pin,key):
    grant,bindings,rows = approval(pin)
    FORMAL.mkdir(mode=0o700)
    pins = {}
    _keep(FORMAL,pins,"grant.json",canonical(grant))
    budget = dict(calls=0,spent=0,reserved=0,elapsed=0)
    for slot,(method,n) in enumerate(p.ORDER,1):
        require(e._files(FORMAL) == pins)
        binding = bindings[n]
        folder = FORMAL / str(slot)
        folder.mkdir(mode=0o700)
        start = dict(slot=slot,method=method,batch=grant["batch"],grant=grant["id"],
                     attempt=str(uuid4()),binding=asdict(binding),utc=p._now(),expires=grant["expires"])
        save(folder/"start.json",canonical(start))
        end = dict(start=digest(canonical(start)),files={},status="rejected")
        began = monotonic_ns()
        def fresh():
            return _fresh(pin,grant,slot,start,binding,rows[n])
        try:
            require(approval(pin) == (grant,bindings,rows))
            expected = fresh()
            packet = expected[0]
            _keep(folder,end["files"],"input.json",packet)
            if method == "C":
                display = _dispatch(pin,folder,start,grant,rows[n],expected,end,budget,key)
            else:
                view = p.methods.present(method,binding.experiment)
                p.methods.verify(view,packet,binding.experiment,binding.packet_sha256)
                _keep(folder,end["files"],"view.json",canonical(dict(
                    asdict(view),assessment=_decode(view.assessment))))
                display = c.panel(packet,view)
            require(fresh() == expected)
            _keep(folder,end["files"],"panel.json",display)
            end["status"] = "complete"
        except c.Rejection as fault:
            end["failure"] = str(fault)
        except TimeoutError:
            end["status"] = "timeout"
        except Exception as fault:
            end["failure"] = type(fault).__name__
        end.update(utc=p._now(),duration_ns=monotonic_ns()-began,budget=budget.copy(),
                   fallback=None if end["status"] == "complete" else "current_review_only")
        hashes = dict(end["files"])
        _keep(folder,hashes,"end.json",canonical(end))
        pins[f"{slot}/start.json"] = end["start"]
        pins.update({f"{slot}/{k}":h for k,h in hashes.items()})
        require(e._files(FORMAL) == pins)
        if end["status"] != "complete":
            break
    return freeze()
