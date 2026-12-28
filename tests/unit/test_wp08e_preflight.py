"""Unscored count-only checks with inert HTTP and generic packets."""
from pathlib import Path
import socket
import subprocess
import sys
import unittest
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from tests import wp08e_preflight as c
from tests.unit.test_wp08e_advisory import harness, block_network


def reply(count):
    return c.Reply(c.canonical(dict(object="response.input_tokens",input_tokens=count)),5,"req_mock")


class Preflight(unittest.TestCase):
    def setUp(self):
        self.net = self.enterContext(patch.object(socket,"socket",side_effect=AssertionError))
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        packets,_ = harness()
        self.rows,self.bodies = [],[]
        for n,packet in enumerate(packets.values(),1):
            wire = c.digest(c.e.p.request(packet))
            body = c.payload(packet,wire)
            self.bodies.append(body)
            self.rows.append(dict(slot=n, experiment=c.e.inputs.VARIANTS[n-1],packet=c.digest(packet),
                                  generation=wire,counting=c.digest(body),local=1000))
        self.plan = dict(version=c.VERSION,policy=c.POLICY,rows=self.rows)
        c.save(self.root/"plan.json",c.canonical(self.plan))

    def tearDown(self):
        self.net.assert_not_called()

    def finish(self,n,count=1300):
        start = c._start(self.root,self.plan,n)
        folder = self.root/str(n)
        c.save(folder/"dispatch.json",c.canonical(dict(attempt=start["attempt"],counting=start["row"]["counting"])))
        end = c._record(folder,start,reply(count))
        c.save(folder/"end.json",c.canonical(end))

    def test_fields(self):
        for body,row in zip(self.bodies,self.rows):
            c._check_request(body,row)
            data = c._decode(body)
            self.assertEqual(set(data),{"model","input","instructions","text","tools","reasoning","truncation"})
            self.assertEqual(data["model"],"gpt-5.4-mini-2026-03-17")
            self.assertEqual(c.canonical(data["text"]["format"]["schema"]), c.e.advisory.SCHEMA)
            self.assertEqual(data["instructions"], c.e.advisory.PROMPT)

    def test_endpoint(self):
        for host,path in (("api.openai.com","/v1/responses"),("other",c.PATH),
                          ("api.openai.com",c.PATH+"?redirect")):
            con = Mock(host=host)
            with self.assertRaises(ValueError):
                c._exchange(con,path,self.bodies[0],self.rows[0],"id","inert")
            con.request.assert_not_called()

    def test_only_one_post(self):
        con = Mock(host=c.HOST)
        con.getresponse.return_value.status = 307
        status,_,_ = c._exchange(con,c.PATH,self.bodies[0],self.rows[0],"id","inert")
        self.assertEqual(status,307)
        con.request.assert_called_once()
        self.assertEqual(con.request.call_args.args[:2],("POST","/v1/responses/input_tokens"))
        con.close.assert_called_once()

    def test_reject_modified(self):
        for change in (dict(model="other"),dict(input="altered"),dict(text={}),dict(tools=["bad"]),
                       dict(max_output_tokens=1),dict(instructions="other")):
            body = c.canonical(dict(c._decode(self.bodies[0]),**change))
            with self.assertRaises(ValueError):
                c._check_request(body,dict(self.rows[0],counting=c.digest(body)))
        with self.assertRaises(ValueError):
            c._check_request(self.bodies[0],self.rows[1])

    def test_timeout_no_retry(self):
        con = Mock(host=c.HOST)
        con.getresponse.side_effect = TimeoutError()
        with self.assertRaises(TimeoutError):
            c._exchange(con,c.PATH,self.bodies[0],self.rows[0],"id","inert")
        con.request.assert_called_once()
        con.close.assert_called_once()

    def test_interrupt_no_replay(self):
        c._start(self.root,self.plan,1)
        self.assertEqual(c._audit(self.root,self.plan)[0]["status"],"interrupted")
        for n in (1,2):
            with self.assertRaises(ValueError):
                c._start(self.root,self.plan,n)

    def test_shape(self):
        for r in [reply(False),reply(0),reply(-1),reply("123"),reply(1.1),
                  c.Reply(b"{}",10,None),c.Reply(b"invalid",1,None),
                  c.Reply(b'{"object":"response.input_tokens","input_tokens":123,"extra":1}',1,None),
                  c.Reply(reply(30).body,45001,None),c.Reply(reply(30).body,1,None,403)]:
            with self.assertRaises(ValueError):
                c._count(r)

    def test_excess_stops(self):
        self.finish(1,4001)
        self.assertEqual(c._audit(self.root,self.plan)[0]["status"],"over_limit")
        with self.assertRaises(ValueError):
            c._start(self.root,self.plan,2)

    def test_order_and_maximum(self):
        for n in (0,2,6):
            with self.assertRaises(ValueError):
                c._start(self.root,self.plan,n)
        for n in range(1,6):
            self.finish(n,4000)
            with self.assertRaises(ValueError):
                c._start(self.root,self.plan,n)
        with self.assertRaises(ValueError):
            c._start(self.root,self.plan,6)

    def test_no_generation(self):
        self.assertIsNone(c.e._OWNER)
        self.assertEqual(c.POLICY["generation"],0)
        with self.assertRaises(ValueError):
            c.e._approval(c.digest(c.canonical(self.plan)))
        with self.assertRaises(ValueError):
            c.e.transport._once(self.plan,self.bodies[0],"test",None)

    def test_inspect_and_tamper(self):
        for n in range(1,6):
            self.finish(n)
        raw = c._index(self.root,self.plan)
        c.save(self.root/"seal.json",raw)
        pin = c.digest(raw)
        self.assertEqual(c.inspect(self.root,pin)["rows"][0]["margin"],2700)
        result = subprocess.run([sys.executable,"-B","-m",__name__,str(self.root),pin],
                                capture_output=True,timeout=15)
        self.assertEqual(result.returncode,0,result.stderr)
        self.assertEqual(c._index(self.root,self.plan),raw)
        (self.root/"2/response.json").write_bytes(reply(1500).body)
        with self.assertRaises(ValueError):
            c.inspect(self.root,pin)


if __name__ == "__main__":
    sys.addaudithook(block_network)
    assert len(c.inspect(Path(sys.argv[1]),sys.argv[2])["rows"]) == 5
