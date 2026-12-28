"""D38 post-incident replication. No transport, approval creation or scoring."""
from dataclasses import asdict
import re
from time import time

from tests import wp08e_execution as e, wp08e_preflight as c
from tests.wp08e_execution import _decode, _file, canonical, digest, require, save, v2

STOPPED = "88c40ebe46c3f5cd7d2736fb08c0d9bedbc47e2262efbfd40159d46a71d4e13b"
PRIOR = "a72e3f7a401072bbaa7c996b4d8a2c6284fa3f588faae058cf23fc6aecf91a48"
SPEC = "cb126cd4c3ec3c2246b50eb9ef41e9c1a13efef811158990054a7e2722c84703"
# Accepted offline body measurements, never billing authority.
LOCAL = (1391, 1373, 1394, 1368, 1394)
BATCH_ID = "WP08E.5/post-incident/2.0/01"
FILES = (*e.ARCHIVES, "tests/wp08e_citations_v2.py", "tests/unit/test_wp08e_citations_v2.py",
         "tests/wp08e_successor.py", "tests/unit/test_wp08e_successor.py")


def plan():
    prior, bindings, old = e._revision()
    require(prior == PRIOR and digest(v2.PROMPT.encode() + v2.SCHEMA) == v2.SPEC == SPEC)
    require(e._inspect(e.HISTORY, STOPPED)["original"] == e.ORIGINAL)
    require(digest(_file(e.BILLING, "owner.json")) == digest(_file(e.HISTORY, "grant.json")))
    require(digest(_file(e.BILLING, "supplement_receipt.json")) ==
            "b9b88a81bdce3f7f7f83537a8b8a51bfc8ef6977194f9f42ec74bc64175ffd36")
    require(e._measurements(bindings, old) == (995, 977, 998, 972, 998))
    require(tuple(b.experiment for b in bindings) == e.inputs.VARIANTS and
            c.POLICY["endpoint"] == "https://" + c.HOST + c.PATH)
    rows = []
    for i, (b, previous, local) in enumerate(zip(bindings, old, LOCAL, strict=True), 1):
        packet = e.inputs.read_packet(e.methods._ROOT, e.methods._PIN, b.experiment)
        require(e.advisory._check_packet(b, packet) == packet)
        generation = digest(v2.request(packet))
        require(generation != previous["sha256"])
        body = c.revised_payload(packet, generation)
        rows.append(dict(slot=i, experiment=b.experiment, packet=b.packet_sha256, spec=SPEC,
                         generation=generation, counting=digest(body), local=local))
    return dict(version=c.VERSION, batch_id=BATCH_ID, predecessor=PRIOR, stopped=STOPPED,
                implementation={name: digest(_file(e.PROJECT, name)) for name in FILES},
                original=e.ORIGINAL, prompt=digest(v2.PROMPT.encode()), schema=digest(v2.SCHEMA),
                packets=[asdict(b) for b in bindings], order=[list(pair) for pair in e.p.ORDER],
                policy=c.POLICY, proposed=e.POLICY, rows=rows,
                roots=[p.relative_to(e.PROJECT).as_posix() for p in (c.ATTEMPTS, e.ROOT)])


def verified_plan(pin):
    proof = _file(e.SUCCESSOR, "offline.json")
    require(digest(proof) == pin)
    data = _decode(proof)
    manifest = plan()
    require(data["passed"] is True and data["plan"] == digest(canonical(manifest))
            and _file(e.SUCCESSOR, "plan.json") == canonical(manifest)
            and {"focused.txt", "regression.txt"} <= data["evidence"].keys())
    for name, expected in data["evidence"].items():
        require(digest(_file(e.SUCCESSOR, name)) == expected)
    return manifest


def measurements(manifest, receipt):
    require(receipt != e.PREFLIGHT and _file(c.ATTEMPTS, "plan.json") == canonical(manifest))
    records = c.inspect(c.ATTEMPTS, receipt)
    require(records["generations"] == records["nanos"] == 0)
    values = []
    for row, actual in zip(manifest["rows"], records["rows"], strict=True):
        require(all(actual[k] == value for k, value in row.items())
                and actual["status"] == "verified" and row["spec"] == SPEC
                and set(actual["files"]) == {"start.json", "dispatch.json", "response.json", "end.json"}
                and type(actual["count"]) is int and 0 < actual["count"] <= e.POLICY["input_tokens"])
        values.append(actual["count"])
    require(len(values) == 5)
    return records, tuple(values)


def inventory(receipt, proof):
    manifest = verified_plan(proof)
    records, values = measurements(manifest, receipt)
    old = _decode(_file(e.BILLING, "supplement_V1.2.json"))
    return dict(version="2.0", plan=manifest, offline=proof, validation=_decode(_file(e.SUCCESSOR,"offline.json")),
                historical_pins=old["pins"], archives=e.ARCHIVES, dependencies=old["dependencies"],
                versions=old["versions"], python=old["python"], methods=old["methods"],
                preflight=receipt, records=records, authorized_nanos=0, generation_authorized=False,
                projected_nanos=sum(values)*750 + 5*1200*4500)


def prepare_inventory(receipt, proof):
    data = canonical(inventory(receipt, proof))
    save(e.SUCCESSOR/"inventory.json", data)
    require(_file(e.SUCCESSOR, "inventory.json") == data)
    return digest(data)


def batch_digest(supplement, seal):
    return digest(canonical(dict(batch_id=BATCH_ID, supplement=supplement, receipt=seal, policy=e.POLICY)))


def check_seal(record, supplement, receipt):
    require(record["status"] == "SEALED" and record["batch_id"] == BATCH_ID
            and record["original"] == e.ORIGINAL and record["stopped"] == STOPPED
            and record["supplement"] == supplement and record["preflight"] == receipt
            and receipt != e.PREFLIGHT and supplement != PRIOR
            and isinstance(record["receipt_id"], str) and record["receipt_id"].strip()
            and record["receipt_id"] != "71dc16fe-a6aa-46f3-b5f8-c07bad2e9e51")
    for field in ("addendum", "masking"):
        require(re.fullmatch("[0-9a-f]{64}", record[field]) and record[field] != "0"*64)
    require(record["addendum"] != record["masking"])


def approval(pin):
    require(e._OWNER is not None and pin == e._OWNER)
    raw = _file(e.SUCCESSOR, "inventory.json")
    doc = _decode(raw)
    receipt = doc["preflight"]
    require(raw == canonical(inventory(receipt, doc["offline"])))
    supplement = digest(raw)
    public = _file(e.SUCCESSOR, "supplement_receipt.json")
    check_seal(_decode(public), supplement, receipt)
    batch = batch_digest(supplement, digest(public))
    grant = e._grant(_file(e.SUCCESSOR, "owner.json"), pin, supplement, digest(public), batch, time())
    require(grant["pricing_verified"] is True and grant["r23_confirmed"] is True
            and grant["id"] != _decode(_file(e.HISTORY, "grant.json"))["id"]
            and grant["input_proof"] == dict(basis="verified_preflight", receipt=receipt))
    return grant, e.p.formal_plan(), doc["plan"]["rows"], tuple(r["count"] for r in doc["records"]["rows"])
