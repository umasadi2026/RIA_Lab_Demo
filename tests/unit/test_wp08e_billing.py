"""Offline D38 billing gate. No formal method execution, grant or provider traffic."""
from dataclasses import replace
from pathlib import Path
import shutil
import socket
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tests import wp08e_execution as e, wp08e_preflight as counts
from tests.unit.test_wp08e_execution import response
from tests.unit.test_wp08e_advisory import harness


def usage(a, b, cached=0):
    return dict(input_tokens=a, output_tokens=b, total_tokens=a+b,
                input_tokens_details=dict(cached_tokens=cached))


class Billing(unittest.TestCase):
    def setUp(self):
        self.net = self.enterContext(patch.object(socket, "socket", side_effect=AssertionError))
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.plan = e.p.formal_plan()
        self.wire = e._decode(e._file(e.PREP,"supplement.json"))["wire"]
        self.end = dict(status="usage_unknown")
        self.files = {}
        self.budget = dict(spent=0,elapsed=0)

    def tearDown(self):
        self.net.assert_not_called()
        self.assertIsNone(e._OWNER)
        self.assertIsNone(e._ACTIVE)

    def account(self, reply, expected=1000):
        return e._account(reply, expected, self.root, self.files, self.end, self.budget)

    def saved(self):
        raw = (self.root/"usage.json").read_bytes()
        self.assertEqual(e.digest(raw), self.files["usage.json"])
        return e._decode(raw)

    def test_actual_receipt(self):
        values = e._measurements(self.plan,self.wire)
        self.assertEqual(values,(995,977,998,972,998))
        self.assertEqual(sum(values),4940)

    def test_missing_or_modified_receipt(self):
        copy = self.root/"attempts"
        shutil.copytree(counts.ROOT,copy)
        counts.inspect(copy,e.PREFLIGHT)
        with self.assertRaises(ValueError):
            counts.inspect(copy,"0"*64)
        target = copy/"1/response.json"
        target.write_bytes((copy/"2/response.json").read_bytes())
        with self.assertRaises(ValueError):
            counts.inspect(copy,e.PREFLIGHT)
        target.unlink()
        with self.assertRaises((ValueError, OSError, KeyError)):
            counts.inspect(copy,e.PREFLIGHT)

    def test_changed_assignment_and_wire(self):
        b = self.plan[0]
        for other in (self.plan[1],replace(b,packet_sha256="0"*64),replace(b,manifest_sha256="0"*64)):
            with self.assertRaises(ValueError):
                e._measurements((other,*self.plan[1:]),self.wire)
        with self.assertRaises(ValueError):
            e._measurements(self.plan,self.wire[::-1])

    def test_settings_drift_even_with_rehashed_payload(self):
        raw = harness()[0]["unit"]
        obj = e._decode(e.p.request(raw))
        for changes in (dict(model="other"),dict(instructions="changed"),dict(text={}),
                        dict(store=True),dict(reasoning={"effort":"low"}),dict(tools=["other"])):
            altered = e.canonical(dict(obj,**changes))
            row = dict(generation=e.digest(altered),counting=e.digest(altered),packet=e.digest(raw))
            with self.assertRaises(ValueError):
                counts._check_request(altered,row)

    def test_seal_links_only(self):
        # Structural test with an inert name, never written as an evaluator receipt.
        record = dict(original=e.ORIGINAL,preflight=e.PREFLIGHT,supplement="fixture",
                      status="SEALED",receipt_id="inert-test")
        e._check_seal(record,"fixture")
        for k in record:
            with self.assertRaises(ValueError):
                e._check_seal(dict(record,**{k:""}),"fixture")
        with self.assertRaises(ValueError):
            e._check_seal(record,"different")

    def test_default_deny(self):
        self.assertEqual(e.p.AUTHORIZED_NANOS,0)
        with self.assertRaises(ValueError):
            e._approval(e.PREFLIGHT)
        with self.assertRaises(ValueError):
            e.consume(None,b"{}", "inert")

    def test_reserve_full_and_settle_cache(self):
        self.assertEqual(e.p.reserve(4,33600000,180000,e.POLICY["input_tokens"]),8400000)
        self.account(response())
        self.assertEqual(self.saved()["cost"],2730000)
        self.assertEqual(self.budget["spent"],2730000)

    def test_lower_than_measured_stops(self):
        with self.assertRaises(ValueError):
            self.account(response(usage=usage(999,100)))
        self.assertEqual(self.saved()["cost"],1199250)
        self.assertEqual(self.end["status"],"limit_failure")

    def test_higher_than_measured_stops(self):
        with self.assertRaises(ValueError):
            self.account(response(usage=usage(1001,100)))
        self.assertEqual(self.saved()["cost"],1200750)

    def test_overage_preserved(self):
        with self.assertRaises(ValueError):
            self.account(response(usage=usage(4001,1200)),4000)
        self.assertEqual(self.saved()["cost"],8400750)
        self.assertEqual(self.budget["spent"],8400750)

    def test_output_limit(self):
        with self.assertRaises(ValueError):
            self.account(response(usage=usage(1000,1201)))
        self.assertEqual(self.saved()["usage"]["output_tokens"],1201)

    def test_bad_total(self):
        with self.assertRaises(ValueError):
            self.account(response(usage=dict(usage(1000,500),total_tokens=0)))
        self.assertIsNone(self.saved()["cost"])
        self.assertEqual(self.end["status"],"usage_unknown")

    def test_missing_usage(self):
        with self.assertRaises(TypeError):
            self.account(response(usage=None))
        self.assertIsNone(self.saved()["cost"])
        self.assertEqual(self.end["status"],"usage_unknown")

    def test_discrepant_cost(self):
        with self.assertRaises(ValueError):
            self.account(response(cost_nanos=9000000))
        self.assertEqual(self.saved()["reported_nanos"],9000000)
        self.assertEqual(self.saved()["cost"],2730000)

    def test_cumulative_limit(self):
        self.budget["spent"] = e.p.LIMIT-1
        with self.assertRaises(ValueError):
            self.account(response())
        self.assertEqual(self.budget["spent"],44729999)
