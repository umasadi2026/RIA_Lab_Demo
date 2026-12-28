"""Synthetic V2 workflow. No formal inputs, credentials or network."""
import json
from pathlib import Path
import socket
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from tests import wp08e_successor as s
from tests.unit.test_wp08e_advisory import harness, sample
from tests.unit.test_wp08e_execution import response
from tests.unit.test_wp08e_preflight import reply
from tests.wp08e_inputs import canonical, digest, save

c, e, v = s.c, s.e, s.v2


class Successor(unittest.TestCase):
    def setUp(self):
        self.net = self.enterContext(patch.object(socket, "socket", side_effect=AssertionError))
        self.tmp = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(patch.object(c, "ATTEMPTS", self.tmp/"counts"))
        self.enterContext(patch.object(e, "ROOT", self.tmp/"formal"))
        self.enterContext(patch.object(e, "SUCCESSOR", self.tmp))
        self.packets, self.plan = harness()
        self.enterContext(patch.object(e.inputs, "VARIANTS", tuple(self.packets)))
        self.enterContext(patch.object(e.inputs, "read_packet", side_effect=lambda r,p,n:self.packets[n]))
        self.rows = []
        for i, (exp, packet) in enumerate(self.packets.items(), 1):
            gen = digest(v.request(packet))
            self.rows.append(dict(slot=i, experiment=exp, packet=digest(packet), generation=gen,
                                  counting=digest(c.revised_payload(packet,gen)), spec=s.SPEC, local=900))
        self.manifest = dict(policy=c.POLICY, rows=self.rows, version=c.VERSION)
        self.grant = dict(batch="unit", id="inert", expires=4102444800, supplement="test", seal="mock",
                          input_proof=dict(basis="verified_preflight",receipt="fixture"))

    def tearDown(self):
        self.net.assert_not_called()
        self.assertIsNone(e._ACTIVE)
        self.assertIsNone(e._OWNER)

    def test_count_transport_and_drift(self):
        packet = self.packets["unit"]
        row = self.rows[0]
        data = json.loads(v.request(packet))
        body = c.revised_payload(packet,row["generation"])
        self.assertEqual(json.loads(body), {k:data[k] for k in c.FIELDS})
        con = Mock(host=c.HOST)
        con.getresponse.return_value.status = 200
        c._exchange(con,c.PATH,body,row,"attempt","dummy")
        con.request.assert_called_once()
        self.assertEqual(con.request.call_args.args[:3],("POST","/v1/responses/input_tokens",body))
        for change in (dict(instructions="other"),dict(model="other"),dict(text={}),dict(input="{}")):
            bad = canonical(dict(json.loads(body),**change))
            with self.assertRaises(ValueError):
                c._check_request(bad,dict(row,counting=digest(bad)))
        with self.assertRaises(ValueError):
            e._envelope(e.p.request(packet),packet,"attempt")

    def counts(self):
        c.ATTEMPTS.mkdir()
        save(c.ATTEMPTS/"plan.json",canonical(self.manifest))
        def wait(worker,host,child,body,attempt,key,began,deadline):
            host.close()
            child.close()
            self.assertEqual(deadline-began,45000000000)
            row, = [r for r in self.rows if r["counting"]==digest(body)]
            save(c.ATTEMPTS/str(row["slot"])/"dispatch.json",
                 canonical(dict(attempt=attempt,counting=digest(body))))
            return reply(1000)
        with patch.object(c,"plan",return_value=self.manifest), patch.object(e.p,"formal_plan",return_value=self.plan), \
                patch.object(e.transport,"_wait",side_effect=wait) as mock:
            for i in range(1,6):
                self.assertEqual(c._attempt(self.manifest,i,None),"verified")
            self.assertEqual(mock.call_count,5)
        raw = c._index(c.ATTEMPTS,self.manifest)
        save(c.ATTEMPTS/"seal.json",raw)
        return digest(raw)

    def test_count_receipt_and_inventory(self):
        pin = self.counts()
        with self.assertRaises(ValueError):
            c._start(c.ATTEMPTS,self.manifest,1)
        self.assertEqual(s.measurements(self.manifest,pin)[1],(1000,)*5)
        with patch.object(s,"verified_plan",return_value=self.manifest):
            save(self.tmp/"offline.json",b"{}")
            result = s.prepare_inventory(pin,"unit")
            self.assertEqual(result,digest(canonical(s.inventory(pin,"unit"))))
            with self.assertRaises(FileExistsError):
                s.prepare_inventory(pin,"unit")
        for wrong in (e.PREFLIGHT,"f"*64):
            with self.assertRaises(ValueError):
                s.measurements(self.manifest,wrong)
        with self.assertRaises(ValueError):
            s.measurements(dict(self.manifest,rows=self.rows[::-1]),pin)
        target = c.ATTEMPTS/"2/response.json"
        target.write_bytes(reply(700).body)
        with self.assertRaises(ValueError):
            s.measurements(self.manifest,pin)
        target.unlink()
        with self.assertRaises((ValueError,KeyError,OSError)):
            s.measurements(self.manifest,pin)

    def test_terminal_timeout_stops_once(self):
        with patch.object(c.sys.stdin,"isatty",return_value=True), \
                patch.object(c.getpass,"getpass",return_value="dummy") as entry, \
                patch.object(s,"verified_plan",return_value=self.manifest), \
                patch.object(c,"plan",return_value=self.manifest), \
                patch.object(e.p,"formal_plan",return_value=self.plan), \
                patch.object(e.transport,"_wait",side_effect=TimeoutError) as wait, \
                patch.object(c.mp,"get_context",return_value=Mock(Pipe=Mock(return_value=(Mock(),Mock())))), \
                patch("builtins.print"):
            with self.assertRaises(ValueError):
                c.run("inert")
            with self.assertRaises(ValueError):
                c.run("inert")
            entry.assert_called_once()
            wait.assert_called_once()
        self.assertEqual([r["status"] for r in c._audit(c.ATTEMPTS,self.manifest)],
                         ["timeout"]+["not_run"]*4)
        self.assertFalse((self.tmp/"inventory.json").exists())

    def test_grant_chain_in_memory(self):
        # No owner file or real grant. Only inert data under a mocked clock.
        proof = dict(passed=True,plan=digest(canonical(self.manifest)),
                     evidence={"focused.txt":digest(b"unit"),"regression.txt":digest(b"unit")})
        for name in proof["evidence"]:
            save(self.tmp/name,b"unit")
        save(self.tmp/"plan.json",canonical(self.manifest))
        save(self.tmp/"offline.json",canonical(proof))
        token = digest(canonical(proof))
        pin = self.counts()
        with patch.object(s,"plan",return_value=self.manifest), patch.object(e.p,"formal_plan",return_value=self.plan):
            with self.assertRaises(ValueError):
                s.verified_plan("incorrect")
            inv = s.prepare_inventory(pin,token)
            public = canonical(dict(status="SEALED",batch_id=s.BATCH_ID,original=e.ORIGINAL,
                                    stopped=s.STOPPED,supplement=inv,preflight=pin,receipt_id="inert",
                                    addendum="a"*64,masking="b"*64))
            grant = dict(self.grant, id="50000000-0000-4000-9000-000000000010",expires=2,
                         supplement=inv,seal=digest(public),batch=s.batch_digest(inv,digest(public)),
                         original=e.ORIGINAL,authorized=True,policy=e.POLICY,pricing_verified=True,
                         account_standard_global=True,snapshot_verified=True,data_terms_verified=True,
                         supplement_accepted=True,r23_confirmed=True,
                         input_proof=dict(basis="verified_preflight",receipt=pin))
            def read(root,name):
                if root==self.tmp and name=="owner.json":
                    return canonical(grant)
                if root==self.tmp and name=="supplement_receipt.json":
                    return public
                if root==e.HISTORY and name=="grant.json":
                    return b'{"id":"old"}'
                return e._file(root,name)
            with patch.object(s,"_file",side_effect=read), patch.object(s,"time",return_value=1):
                key = digest(canonical(grant))
                with patch.object(e,"_OWNER",key):
                    self.assertEqual(e._approval(key)[3],(1000,)*5)
                for change in (dict(input_proof=e.BASIS),dict(r23_confirmed=False),
                               dict(batch="old"),dict(supplement=s.PRIOR)):
                    original = grant.copy()
                    grant.update(change)
                    key = digest(canonical(grant))
                    with patch.object(e,"_OWNER",key), self.assertRaises(ValueError):
                        e._approval(key)
                    grant.update(original)

    def test_missing_and_old_authority(self):
        with self.assertRaises(ValueError):
            e.execute()
        with self.assertRaises(ValueError):
            e._approval("inert")
        with self.assertRaises(ValueError):
            s.approval("inert")
        record = dict(batch_id=s.BATCH_ID, original=e.ORIGINAL, stopped=s.STOPPED, status="SEALED",
                      supplement="new",preflight="fresh",receipt_id="unit",addendum="1"*64,masking="2"*64)
        s.check_seal(record,"new","fresh")
        for key in record:
            with self.assertRaises(ValueError):
                s.check_seal(dict(record,**{key:""}),"new","fresh")
        with self.assertRaises(ValueError):
            s.check_seal(dict(record,preflight=e.PREFLIGHT),"new",e.PREFLIGHT)
        prior = canonical(dict(self.grant,id="50000000-0000-4000-9000-000000000010",
                               input_proof=e.BASIS, supplement=s.PRIOR, batch="old"))
        with self.assertRaises(ValueError):
            e._grant(prior,digest(prior),"new","new",s.batch_digest("new","new"),0)

    def capture(self, fault=None):
        def send(slot,body,attempt,key):
            e.consume(slot,body,attempt)
            if fault=="timeout":
                raise TimeoutError
            if fault=="interrupt":
                raise KeyboardInterrupt
            if fault=="duplicate":
                e.consume(slot,body,attempt)
            exp = self.rows[slot.number-11]["experiment"]
            data = sample(exp)
            if fault=="citation":
                data["key_observation"]["citations"][0].update(source="assessment",key="alias",quote=None)
            obj = json.loads(response().body)
            obj["output"][0]["content"][0]["text"] = canonical(data).decode()
            return response(output=obj["output"])
        fake = (self.grant,self.plan,self.rows, (999 if fault=="usage" else 1000,)*5)
        with patch.object(e,"_approval",return_value=fake), patch.object(e.transport,"_once",side_effect=send) as sent:
            pin = e._capture("inert",self.grant,self.plan,None)
            self.assertEqual(sent.call_count,1 if fault else 5)
            with self.assertRaises(FileExistsError):
                e._capture("inert",self.grant,self.plan,None)
        return e.inspect(pin)

    def test_workflow(self):
        with patch.object(e,"current",wraps=e.current) as current:
            sealed = self.capture()
        self.assertEqual(current.call_count,10)
        self.assertEqual([r["status"] for r in sealed["slots"]],["complete"]*15)
        for i,row in enumerate(self.rows,11):
            folder = e.ROOT/str(i)
            reservation = json.loads((folder/"reservation.json").read_bytes())
            self.assertEqual(reservation["exchange"]["body_sha256"],row["generation"])
            self.assertEqual(reservation["receipt"],"fixture")
            self.assertEqual(reservation["nanos"],8400000)
            self.assertEqual(json.loads((folder/"usage.json").read_bytes())["receipt"],"fixture")
        end = json.loads((e.ROOT/"15/end.json").read_bytes())
        self.assertEqual(end["budget"]["reserved"],42000000)
        self.assertEqual(end["budget"]["spent"],5*2730000)

    def stopped(self, fault, status):
        index = self.capture(fault)
        self.assertEqual([r["status"] for r in index["slots"]],["complete"]*10+[status]+["not_run"]*4)
        self.assertIn("11/sent.json",index["files"])
        self.assertNotIn("11/citations.json",index["files"])
        return index

    def test_citation(self):
        self.assertIn("11/final.bin",self.stopped("citation","rejected")["files"])

    def test_usage(self):
        self.assertIn("11/usage.json",self.stopped("usage","limit_failure")["files"])

    def test_timeout(self):
        self.stopped("timeout","timeout")

    def test_duplicate(self):
        self.stopped("duplicate","usage_unknown")

    def test_interruption(self):
        with self.assertRaises(KeyboardInterrupt):
            self.capture("interrupt")
        index = e.inspect(e.freeze())
        self.assertEqual(index["slots"][10]["status"],"interrupted")
        with self.assertRaises(FileExistsError):
            e.freeze()
