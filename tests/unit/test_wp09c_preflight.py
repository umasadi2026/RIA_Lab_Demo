"""D40 offline only. All counts are synthetic. No owner prompt or real connection."""
from pathlib import Path
import socket
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from tests import wp09c_preflight as c


def offline_worker(pipe,pin,n,folder):
    with patch.object(c,"PREP",folder), patch.object(c,"COUNT",folder/"attempts"), \
            patch.object(socket,"socket",side_effect=AssertionError), \
            patch.object(c.http.client,"HTTPSConnection") as conn:
        reply = conn.return_value.getresponse.return_value
        reply.status = 200
        reply.read.return_value = b'{"object":"response.input_tokens","input_tokens":123}'
        reply.getheader.return_value = "offline_spawn"
        c._worker(pipe,pin,n)


class Preflight(TestCase):
    def setUp(self):
        folder = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(patch.object(c,"PREP",folder))
        self.enterContext(patch.object(c,"COUNT",folder/"attempts"))
        self.net = self.enterContext(patch.object(socket,"socket",side_effect=AssertionError))
        self.connection = self.enterContext(patch.object(c.http.client,"HTTPSConnection"))
        self.spec,self.wires = c.plan()
        plan = c.canonical(self.spec)
        c.save(folder/"plan.json",plan)
        for k,v in self.wires.items():
            c.save(folder/k,v)
        c.save(folder/"regression.txt",b"test")
        proof = c.canonical(dict(plan=c.digest(plan),passed=True,log=c.digest(b"test")))
        self.pin = c.digest(proof)
        c.save(folder/"proof.json",proof)
        c.COUNT.mkdir()
        c.save(c.COUNT/"plan.json",plan)

    def tearDown(self):
        self.net.assert_not_called()

    def simulate(self,n,count=100,http=200):
        response = self.connection.return_value.getresponse.return_value
        response.status = http
        response.read.return_value = c.canonical(dict(object="response.input_tokens",input_tokens=count))
        response.getheader.return_value = "offline_id"

        def wait(worker,host,child,body,attempt,key,began,deadline):
            host.close()
            child.close()
            self.assertEqual(deadline-began,45000000000)
            status,rid,raw = c.dispatch(self.pin,n,body,attempt,key,deadline)
            return c.Reply(raw,20,rid,status)

        with patch.object(c,"_wait",side_effect=wait):
            return c.attempt(self.pin,n,"inert")

    def test_minimal_payloads(self):
        for n in (1,2):
            count = c._decode(self.wires[f"{n}-count.json"])
            future = c._decode(self.wires[f"{n}-inactive.json"])
            self.assertEqual(future,dict(count,store=False,max_output_tokens=600,service_tier="default"))
            self.assertEqual(count["instructions"].encode(),(c.HANDOFF/"instruction.txt").read_bytes())
            self.assertEqual(count["input"].encode(),(c.HANDOFF/f"pair{n}/shared.json").read_bytes())
            self.assertEqual(count["text"],{"format":{"type":"text"}})
            self.assertEqual(count["model"],"gpt-5.4-mini-2026-03-17")
            self.assertEqual(count["tools"],[])
            self.assertEqual(set(count),{"model","input","instructions","text","reasoning","truncation","tools"})

    def test_order_binding_and_replay(self):
        with self.assertRaises(ValueError):
            self.simulate(2)
        for n in (1,2):
            self.assertEqual(self.simulate(n,4000),"verified")
            self.assertEqual(self.connection.call_args.args,("api.openai.com",))
            self.assertTrue(0 < self.connection.call_args.kwargs["timeout"] <= 45)
            self.assertEqual(self.connection.return_value.request.call_args.args[:3],
                             ("POST","/v1/responses/input_tokens",self.wires[f"{n}-count.json"]))
            with self.assertRaises(ValueError):
                self.simulate(n)
        self.assertEqual(self.connection.return_value.request.call_count,2)
        rows = c.inspect_rows(self.spec)
        self.assertEqual(len({x["attempt"] for x in rows}),2)
        self.assertEqual([x["count"] for x in rows],[4000,4000])

    def test_limit(self):
        self.assertEqual(self.simulate(1,4001),"over_limit")
        with self.assertRaises(ValueError):
            self.simulate(2)
        self.assertEqual(c.inspect_rows(self.spec)[1]["status"],"not_run")

    def test_redirect(self):
        self.assertEqual(self.simulate(1,http=307),"failed")
        with self.assertRaises(ValueError):
            self.simulate(2)
        self.connection.return_value.request.assert_called_once()

    def test_wrong_type(self):
        self.assertEqual(self.simulate(1,True),"failed")
        with self.assertRaises(ValueError):
            self.simulate(2)

    def test_timeout(self):
        with patch.object(c,"_wait",side_effect=TimeoutError):
            self.assertEqual(c.attempt(self.pin,1,"inert"),"timeout")
        with self.assertRaises(ValueError):
            self.simulate(2)

    def test_invalid_pin_and_drift(self):
        with self.assertRaises(ValueError):
            c.verified("bad")
        (c.PREP/"1-count.json").write_bytes(self.wires["2-count.json"])
        with self.assertRaises(ValueError):
            self.simulate(1)
        self.connection.assert_not_called()

    def test_changed_receipt(self):
        self.assertEqual(self.simulate(1),"verified")
        (c.COUNT/"1/response.json").write_bytes(b"{}")
        with self.assertRaises(ValueError):
            self.simulate(2)
        self.connection.return_value.request.assert_called_once()

    def test_spawn_and_watchdog(self):
        ctx = c.mp.get_context("spawn")
        process = ctx.Process

        def simulated_process(*,target,args,daemon):
            self.assertIs(target,c._worker)
            return process(target=offline_worker,args=(*args,c.PREP),daemon=daemon)

        with patch.object(ctx,"Process",side_effect=simulated_process):
            for n in (1,2):
                self.assertEqual(c.attempt(self.pin,n,"inert"),"verified")
        self.assertEqual([x["count"] for x in c.inspect_rows(self.spec)],[123,123])

