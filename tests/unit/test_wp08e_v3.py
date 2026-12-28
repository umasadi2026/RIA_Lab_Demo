"""Unscored V3 integration. Synthetic inputs and inert transports only."""
from dataclasses import asdict, replace
import json
from pathlib import Path
from types import SimpleNamespace
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from tests import wp08e_v3_execution as x
from tests.unit import test_wp08e_option_b as generic
from tests.unit.test_wp08e_preflight import reply
from tests.wp08e_v3_counts import canonical, digest, save, e, c, p, journal

v = x.v


class V3(unittest.TestCase):
    def setUp(self):
        self.net = self.enterContext(patch.object(socket,"socket",side_effect=AssertionError))
        self.tmp = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(patch.object(v,"COUNT",self.tmp/"counts"))
        self.enterContext(patch.object(v,"FORMAL",self.tmp/"observations"))
        self.enterContext(patch.object(x,"FORMAL",v.FORMAL))
        self.enterContext(patch.object(v,"PREP",self.tmp))
        self.enterContext(patch.object(x,"PREP",self.tmp))
        w = generic.Workflow("test_rejection")
        self.addCleanup(w.doCleanups)
        w.setUp()
        self.w = w
        self.enterContext(patch.object(c.a,"inputs",SimpleNamespace(**vars(p.inputs))))
        self.enterContext(patch.object(p,"formal_plan",return_value=w.plan))
        original = c.payloads
        self.enterContext(patch.object(c,"payloads",side_effect=lambda b,r,batch,s:original(b,r,w.batch.batch,s)))
        self.rows = []
        for n,b in enumerate(w.plan,1):
            body,count,index = c.payloads(b,w.packets[b.experiment],c.BATCH,n+10)
            self.rows.append(dict(slot=n,advisory_slot=n+10,binding=asdict(b),experiment=b.experiment,
                prompt=digest(c.PROMPT.encode()),catalog=digest(index),local=1200,
                schema=digest(canonical(json.loads(body)["text"]["format"]["schema"])),
                generation=digest(body),counting=digest(count)))
        self.manifest = dict(rows=self.rows,policy=journal.POLICY,version=journal.VERSION)
        self.enterContext(patch.object(v,"verified",return_value=self.manifest))

    def tearDown(self):
        self.net.assert_not_called()
        self.assertIsNone(x._OWNER)

    def test_default_denial(self):
        for pin in (None,"old",v.ACCEPTED):
            with self.assertRaises(ValueError):
                x._capture(pin,None)
        self.assertFalse(v.FORMAL.exists())
        with patch.object(v.sys.stdin,"isatty",return_value=False):
            with self.assertRaises(ValueError):
                v.run("old")
        self.assertFalse(v.COUNT.exists())

    def test_identity(self):
        row = self.rows[0]
        raw,(body,count,idx) = v.current(row)
        self.assertEqual(json.loads(count),{k:json.loads(body)[k] for k in journal.FIELDS})
        data = json.loads(json.loads(body)["input"])
        data.pop("labels")
        self.assertEqual(canonical(data),raw)
        for k in ("generation","counting","schema","catalog","prompt","binding","experiment","advisory_slot"):
            with self.subTest(k=k), self.assertRaises(ValueError):
                v.current(dict(row,**{k:"other"}))

    def start(self):
        self.enterContext(patch.object(p.inputs,"VARIANTS",tuple(self.w.packets)))
        v.COUNT.mkdir()
        save(v.COUNT/"plan.json",canonical(self.manifest))

    def count(self,n,result):
        def wait(worker,host,child,body,attempt,key,began,deadline):
            host.close()
            child.close()
            self.assertEqual(deadline-began,45000000000)
            self.assertEqual(digest(body),self.rows[n-1]["counting"])
            save(v.COUNT/str(n)/"dispatch.json",canonical(dict(attempt=attempt,counting=digest(body))))
            if isinstance(result,Exception):
                raise result
            return result
        with patch.object(e.transport,"_wait",side_effect=wait) as mock:
            status = v._attempt(self.manifest,"proof",n,None)
            mock.assert_called_once()
            return status

    def seal(self):
        raw = journal._index(v.COUNT,self.manifest)
        save(v.COUNT/"seal.json",raw)
        return digest(raw)

    def test_measurements(self):
        self.start()
        for n in range(1,6):
            self.assertEqual(self.count(n,reply(1000+n)),"verified")
        receipt = self.seal()
        save(self.tmp/"offline.json",b"{}")
        prior = canonical(dict(historical_pins={},dependencies={},versions={},python=sys.version,archives={}))
        save(self.tmp/"inventory.json",prior)
        with patch.object(e,"SUCCESSOR",self.tmp), patch.object(v.base,"INVENTORY_V2",digest(prior)):
            doc = v.inventory("proof",receipt)
        self.assertEqual(doc["projected_nanos"],5015*750+27000000)
        self.assertFalse(doc["generation_authorized"])
        for bad in (e.PREFLIGHT,"0"*64):
            with self.assertRaises(ValueError):
                v.measurements(self.manifest,bad)
        with self.assertRaises(ValueError):
            self.count(1,reply(1000))
        (v.COUNT/"2/response.json").write_bytes(reply(1010).body)
        with self.assertRaises(ValueError):
            v.measurements(self.manifest,receipt)

    def test_over_limit(self):
        self.start()
        self.assertEqual(self.count(1,reply(4001)),"over_limit")
        with self.assertRaises(ValueError):
            self.count(2,reply(30))
        with self.assertRaises(ValueError):
            v.measurements(self.manifest,self.seal())

    def test_count_timeout(self):
        self.start()
        self.assertEqual(self.count(1,TimeoutError()),"timeout")
        self.assertEqual(journal.inspect(v.COUNT,self.seal())["rows"][1]["status"],"not_run")

    def test_wrong_reply(self):
        self.start()
        self.assertEqual(self.count(1,replace(reply(5),body=b"{}")),"failed")
        with self.assertRaises(ValueError):
            v.measurements(self.manifest,self.seal())

    def test_count_worker(self):
        self.start()
        row = self.rows[0]
        start = journal._start(v.COUNT,self.manifest,1)
        body = v.current(row)[1][1]
        pipe,conn = Mock(),Mock()
        pipe.recv.return_value = (body,start["attempt"],"inert",v.monotonic_ns()+45000000000)
        response = conn.getresponse.return_value
        response.status = 200
        response.getheader.return_value = "test"
        response.read.return_value = reply(1000).body
        with patch.object(v.mp,"parent_process",return_value=True), patch.object(
                v.http.client,"HTTPSConnection",return_value=conn) as https:
            v._worker(pipe,"proof",1)
            v._worker(pipe,"proof",1)
            https.assert_called_once()
            self.assertEqual(https.call_args.args[0],"api.openai.com")
        conn.request.assert_called_once()
        self.assertEqual(conn.request.call_args.args[:3],("POST","/v1/responses/input_tokens",body))
        self.assertEqual(pipe.send.call_args_list[-1].args,(None,))

    def test_public_receipt(self):
        doc = dict(status="SEALED",original=e.ORIGINAL,batch_id=c.BATCH,supplement="b"*64,
                   preflight="c"*64,receipt_id="fixture",addendum="a"*64,masking="d"*64,
                   stopped=[v.base.prior.STOPPED,v.base.STOPPED_V2])
        old = canonical(dict(receipt_id="old",preflight="former",supplement="prior",masking="e"*64))
        with patch.object(x,"_file",return_value=old):
            x.check_seal(doc,"b"*64,"c"*64)
            for k,bad in dict(batch_id="V2",receipt_id="old",masking="e"*64,addendum="d"*64,
                              stopped=[],original="other",preflight="old",supplement="prior").items():
                with self.assertRaises(ValueError):
                    x.check_seal(dict(doc,**{k:bad}),"b"*64,"c"*64)

    def test_grant_linkage(self):
        # Pure verification of inert bytes. No owner file, capture or real credential.
        doc = dict(preflight="new",offline="proof",records=dict(rows=self.rows))
        supplement = digest(canonical(doc))
        public = canonical(dict(status="SEALED",original=e.ORIGINAL,batch_id=c.BATCH,
            supplement=supplement,preflight="new",receipt_id="generic",addendum="a"*64,
            masking="b"*64,stopped=[v.base.prior.STOPPED,v.base.STOPPED_V2]))
        batch = digest(canonical(dict(batch_id=c.BATCH,supplement=supplement,
                                      receipt=digest(public),policy=e.POLICY)))
        fixture = dict(id="00000000-0000-4000-8000-000000000001",batch=batch,
            supplement=supplement,seal=digest(public),original=e.ORIGINAL,authorized=True,
            expires=200,policy=e.POLICY,account_standard_global=True,data_terms_verified=True,
            snapshot_verified=True,supplement_accepted=True,r23_confirmed=True,pricing_verified=True,
            input_proof=dict(basis="verified_preflight",receipt="new"))
        def read(root,name):
            if root != self.tmp:
                return canonical(dict(id="old",receipt_id="prior",preflight="past",supplement="past"))
            return {"owner.json":grant,"inventory.json":canonical(doc),
                    "supplement_receipt.json":public}[name]
        with patch.object(x,"_file",side_effect=read), patch.object(x,"time",return_value=100), \
                patch.object(v,"inventory",return_value=doc):
            for change in ({},dict(r23_confirmed=False),dict(pricing_verified=False),
                           dict(input_proof=e.BASIS),dict(expires=99),dict(batch="V2"),
                           dict(policy=dict(e.POLICY,retries=1))):
                grant = canonical(dict(fixture,**change))
                pin = digest(grant)
                with patch.object(x,"_OWNER",pin):
                    if not change:
                        self.assertEqual(x.approval(pin)[0],fixture)
                    else:
                        with self.assertRaises(ValueError):
                            x.approval(pin)

    def test_duplicate_terminal_denied_before_prompt(self):
        self.start()
        with patch.object(v.sys.stdin,"isatty",return_value=True), patch.object(v.getpass,"getpass") as prompt:
            with self.assertRaises(ValueError):
                v.run("old")
            prompt.assert_not_called()

    def setup_capture(self):
        grant = dict(batch="fiction",id="inert",expires=4102444800,seal="mock",supplement="mock",
                     input_proof=dict(receipt="simulated"))
        self.pin = digest(canonical(grant))
        records = [dict(row,status="verified",count=1000) for row in self.rows]
        self.enterContext(patch.object(x,"approval",return_value=(grant,self.w.plan,records)))
        self.enterContext(patch.object(p.inputs,"VARIANTS",tuple(self.w.packets)))
        self.enterContext(patch.object(p.methods,"present",side_effect=lambda method,exp:
            p.methods._render(method,self.w.packets[exp],exp,digest(self.w.packets[exp]))))
        self.calls = 0
        def wait(worker,host,child,body,attempt,key,began,deadline):
            host.close()
            child.close()
            i = self.calls
            self.calls += 1
            self.assertEqual(digest(body),self.rows[i]["generation"])
            self.assertTrue((v.FORMAL/str(i+11)/"reservation.json").exists())
            self.assertEqual(deadline-began,45000000000)
            result = self.w.replies[i]
            if isinstance(result,BaseException):
                raise result
            return result
        self.enterContext(patch.object(e.transport,"_wait",side_effect=wait))

    def test_fifteen(self):
        self.setup_capture()
        pin = x._capture(self.pin,None)
        self.assertEqual(self.calls,5)
        self.assertEqual([r["status"] for r in x.inspect(pin)["slots"]],["complete"]*15)
        self.assertEqual(json.loads((v.FORMAL/"15/end.json").read_bytes())["budget"],
                         dict(calls=5,reserved=p.LIMIT,spent=5*(900*750+100*75+500*4500),elapsed=500))
        for i in range(11,16):
            folder = v.FORMAL/str(i)
            panel = json.loads((folder/"panel.json").read_bytes())
            self.assertTrue(panel["human_verification_required"])
            self.assertFalse(panel["execution_authorized"])
            link = json.loads((folder/"citations.json").read_bytes())["key_observation"]["support"][0]
            note, = [n for n in panel["locked"]["notes"] if n["note_id"]==link["locator"]]
            self.assertEqual(link["span"]["quote"],note["note_text"])
        subprocess.run([sys.executable,"-B","-c",
            "from tests.wp08e_execution import _inspect; from pathlib import Path; import sys; "
            "assert len(_inspect(Path(sys.argv[1]),sys.argv[2])['slots'])==15",str(v.FORMAL),pin],check=True)
        with self.assertRaises(FileExistsError):
            x._capture(self.pin,None)
        (v.FORMAL/"11/catalog.json").write_bytes(b"{}")
        with self.assertRaises(ValueError):
            x.inspect(pin)

    def failure(self,status):
        seal = x.inspect(x._capture(self.pin,None))
        self.assertEqual([r["status"] for r in seal["slots"]][10:],[status]+["not_run"]*4)
        self.assertEqual(self.calls,1)
        self.assertFalse((v.FORMAL/"11/panel.json").exists())

    def test_invalid_answer(self):
        self.setup_capture()
        raw = json.loads(self.w.replies[0].body)
        raw["output"][0]["content"][0]["text"] = "{}"
        self.w.replies[0] = replace(self.w.replies[0],body=canonical(raw))
        self.failure("rejected")
        self.assertEqual((v.FORMAL/"11/final.bin").read_bytes(),b"{}")
        self.assertEqual(json.loads((v.FORMAL/"11/end.json").read_bytes())["failure"],"shape/response/closed")

    def test_timeout(self):
        self.setup_capture()
        self.w.replies[0] = TimeoutError()
        self.failure("timeout")

    def test_interruption(self):
        self.setup_capture()
        self.w.replies[0] = KeyboardInterrupt()
        with self.assertRaises(KeyboardInterrupt):
            x._capture(self.pin,None)
        self.assertEqual(x.inspect(x.freeze())["slots"][10]["status"],"interrupted")
        with self.assertRaises(FileExistsError):
            x._capture(self.pin,None)

    def test_usage_drift(self):
        self.setup_capture()
        raw = json.loads(self.w.replies[0].body)
        raw["usage"].update(input_tokens=1001,total_tokens=1501)
        self.w.replies[0] = replace(self.w.replies[0],body=canonical(raw))
        self.failure("limit_failure")
        self.assertTrue((v.FORMAL/"11/usage.json").exists())
