"""Inert verification. No authority, credential or production transport."""
from dataclasses import asdict
import multiprocessing as mp
from pathlib import Path
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic_ns, sleep
import unittest
from unittest.mock import Mock, patch

from tests import wp08e_execution as e, wp08e_transport as t
from tests.unit.test_wp08e_preparation import fixture
from tests.unit.test_wp08e_advisory import harness, sample

p = e.p


def stalled(child):
    child.recv()
    sleep(10)


def response(**change):
    raw = p._decode(fixture("unit").body)
    raw.update(store=False, tools=[], max_output_tokens=1200, reasoning={"effort":"none"},
               truncation="disabled", text={"format":{"type":"json_schema", "strict":True}})
    raw["usage"]["input_tokens_details"] = {"cached_tokens":400}
    raw.update(change)
    return p.Reply(p.canonical(raw), 11, "mock-id")


class Execution(unittest.TestCase):
    def setUp(self):
        self.net = self.enterContext(patch.object(socket, "socket", side_effect=AssertionError))

    def tearDown(self):
        self.net.assert_not_called()

    def test_no_bootstrap(self):
        with self.assertRaises(ValueError):
            e._approval("0"*64)
        with self.assertRaises(ValueError):
            e._capture("0"*64, {}, (), None)
        self.assertIsNone(e._OWNER)
        self.assertIsNone(e._ACTIVE)

    def test_offline_no_formal_ids(self):
        for binding in p.formal_plan():
            with self.subTest(exp=binding.experiment):
                for check in (lambda: p.advisory.validate(binding,b"{}"),
                              lambda: p.advisory.specification(binding),
                              lambda: p.advisory._validate(binding,b"{}",True)):
                    with self.assertRaises(ValueError):
                        check()

    def test_no_dispatch(self):
        ticket = p.Simulation("fake", 1)
        for auth in (None, True, ticket, e._Slot("old",11,"start","batch")):
            with self.assertRaises(ValueError):
                t._once(auth,b"{}", "fake", None)

    def test_expired_wrong_or_modified(self):
        # All records expired in 1970. Validate policy checks against a historical clock.
        old = dict(id="50000000-0000-4000-9000-000000000010",batch="dummy",original=e.ORIGINAL,
                   authorized=True, expires=2, supplement="old", seal="old",policy=e.POLICY,
                   account_standard_global=True,data_terms_verified=True,snapshot_verified=True,
                   supplement_accepted=True)
        raw = p.canonical(old)
        def validate(blob, now=1, pin=None):
            return e._grant(blob,pin or p.digest(blob),"old","old","dummy",now)
        self.assertEqual(validate(raw),old)
        with self.assertRaises(ValueError):
            validate(raw,2)
        with self.assertRaises(ValueError):
            validate(raw+b" ",pin=p.digest(raw))
        for patch_data in (dict(batch="other"),dict(seal="other"),dict(account_standard_global=False),
                           dict(authorized=False),dict(policy=dict(e.POLICY,retries=1)),
                           dict(policy=dict(e.POLICY,model="other"))):
            with self.assertRaises(ValueError):
                validate(p.canonical(dict(old,**patch_data)))

    def test_unproven_bounds(self):
        rows = [dict(counts=[373,420,308,1201])]*5
        proof = dict(reference="inert", basis="documented_provider_upper_bound", extra_max=[2799]*5)
        self.assertEqual(e._bounds(rows,proof),(4000,)*5)
        for bad in (dict(reference=""),dict(extra_max=[2800]*5),dict(extra_max=[None]*5),
                    dict(basis="estimate"),dict(extra_max=[])):
            with self.assertRaises(ValueError):
                e._bounds(rows,dict(proof,**bad))

    def test_wrong_slot_and_binding(self):
        plan = p.formal_plan()
        g = dict(id="fixture",batch="fixture",expires=4102444800)
        meta = dict(slot=11,method="C",batch="fixture",grant="fixture",expires=g["expires"],
                    binding=asdict(plan[0]))
        self.assertEqual(e._identity(11,plan[0],plan,meta,g),("C",0))
        for number,b,changes in ((12,plan[0],{}),(11,plan[1],{}),(11,plan[0],dict(method="A")),
                                 (11,plan[0],dict(grant="other")),(11,plan[0],dict(batch="other"))):
            with self.assertRaises(ValueError):
                e._identity(number,b,plan,dict(meta,**changes),g)

    def test_no_redirect_or_retry(self):
        for code in (302,307,429,500,200):
            con = Mock()
            reply = con.getresponse.return_value
            reply.status = code
            reply.read.return_value = b"fixture"
            result = t._exchange(con,b"{}","mock","inert")
            self.assertEqual(result[0],code)
            con.request.assert_called_once()
            self.assertEqual(con.request.call_args.args[:3], ("POST","/v1/responses",b"{}"))
            con.close.assert_called_once()
            if code != 200:
                with self.assertRaises(ValueError):
                    t.reconcile(p.Reply(b"fixture",1,"id",code))

    def test_connection_failure(self):
        con = Mock()
        con.request.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            t._exchange(con,b"{}", "id","inert")
        con.request.assert_called_once()
        con.close.assert_called_once()

    def test_wall_cancellation(self):
        ctx = mp.get_context("spawn")
        host,child = ctx.Pipe()
        worker = ctx.Process(target=stalled,args=(child,))
        start = monotonic_ns()
        with self.assertRaises(TimeoutError):
            t._wait(worker,host,child,b"{}", "fake",None,start,start+500000000)
        self.assertLess(monotonic_ns()-start,5000000000)
        self.assertTrue(host.closed and child.closed)
        self.assertNotIn(worker,mp.active_children())

    def test_response_and_cache(self):
        obj,usage = t.reconcile(response())
        self.assertEqual(usage["nanos"],2730000)
        self.assertEqual(t.final_text(obj),p.canonical(sample()))
        obj,usage = t.reconcile(response(status="incomplete"))
        self.assertEqual(usage["nanos"],2730000)
        with self.assertRaises(ValueError):
            t.final_text(obj)

    def test_usage_failure(self):
        for bad in (dict(model="other"),dict(service_tier="priority"),dict(usage=None),
                    dict(usage={"input_tokens":0}),dict(usage=dict(input_tokens=1,output_tokens=1,
                    total_tokens=2,input_tokens_details=dict(cached_tokens=2)))):
            with self.assertRaises((KeyError,TypeError,ValueError)):
                t.reconcile(response(**bad))
        for bad in (dict(store=True),dict(tools=["unexpected"]),dict(output=[]),
                    dict(output=[dict(type="reasoning")]),dict(max_output_tokens=1201)):
            with self.assertRaises((KeyError,TypeError,ValueError)):
                t.final_text(t.reconcile(response(**bad))[0])

    def test_generic_failure_inventory(self):
        root = Path(self.enterContext(TemporaryDirectory())).resolve()
        p.save(root/"grant.json", p.canonical(dict(id="expired",batch="inert",seal="dummy",supplement="dummy")))
        folder = root/"1"
        folder.mkdir()
        raw = p.canonical(dict(slot=1,method="A",batch="inert",grant="expired"))
        p.save(folder/"start.json",raw)
        self.assertEqual(p._decode(e._seal(root))["slots"][0]["status"],"interrupted")
        p.save(folder/"end.json",p.canonical(dict(status="rejected", files={}, start=p.digest(raw))))
        result = p._decode(e._seal(root))
        self.assertEqual([s["status"] for s in result["slots"]],["rejected"]+["not_run"]*14)
        with self.assertRaises(FileExistsError):
            p.save(folder/"start.json",raw)
        (folder/"start.json").write_bytes(raw+b" ")
        with self.assertRaises(ValueError):
            e._seal(root)

    def test_mock_worker_success(self):
        worker, host, child = Mock(), Mock(), Mock()
        host.poll.return_value = True
        host.recv.return_value = (200,"mock",response().body)
        now = monotonic_ns()
        reply = t._wait(worker,host,child,b"{}", "id",None,now,now+1000000000)
        host.send.assert_called_once()
        worker.start.assert_called_once()
        self.assertEqual(t.final_text(t.reconcile(reply)[0]),p.canonical(sample()))

    def test_complete_and_interrupted_restart(self):
        packets, plan = harness()
        for stop in (12,16):
            root = Path(self.enterContext(TemporaryDirectory())).resolve()
            p.save(root/"grant.json",p.canonical(dict(id="fixture",batch="generic",
                                                      seal="dummy",supplement="dummy")))
            for number,(method,n) in enumerate(p.ORDER,1):
                folder = root/str(number)
                folder.mkdir()
                start = p.canonical(dict(slot=number,method=method,batch="generic",grant="fixture",
                                         binding=asdict(plan[n])))
                p.save(folder/"start.json",start)
                packet = packets[plan[n].experiment]
                files = {}
                e._keep(folder,files,"input.json",packet)
                if method == "C":
                    e._keep(folder,files,"request.json",p.request(packet))
                    e._keep(folder,files,"reservation.json",b"fixture")
                    e._keep(folder,files,"sent.json",b"fixture")
                    if number == stop:
                        break
                    obj,usage = t.reconcile(response())
                    e._keep(folder,files,"usage.json",p.canonical(usage))
                    e._keep(folder,files,"final.bin",fixture(plan[n].experiment).body)
                    e._keep(folder,files,"citations.json",b"[]")
                else:
                    e._keep(folder,files,"view.json",b"fixture")
                p.save(folder/"end.json",p.canonical(dict(status="complete",start=p.digest(start),
                                                         files=files)))
            index = e._seal(root)
            p.save(root/"seal.json",index)
            got = [s["status"] for s in e._inspect(root,p.digest(index))["slots"]]
            self.assertEqual(got,["complete"]*15 if stop==16 else
                             ["complete"]*11+["interrupted"]+["not_run"]*3)
            child = subprocess.run([sys.executable,"-B","-m",__name__,str(root),p.digest(index)],
                                   capture_output=True,timeout=30)
            self.assertEqual(child.returncode,0,child.stderr)
            with self.assertRaises(FileExistsError):
                p.save(root/"seal.json",index)
            (root/"1/view.json").write_bytes(b"tampered")
            with self.assertRaises(ValueError):
                e._inspect(root,p.digest(index))


if __name__ == "__main__":
    from tests.unit.test_wp08e_advisory import block_network
    sys.addaudithook(block_network)
    assert len(e._inspect(Path(sys.argv[1]),sys.argv[2])["slots"]) == 15
