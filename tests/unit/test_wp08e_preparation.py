"""Generic unscored fixtures only. All transports disabled."""
import json
import socket
import subprocess
import sys
import unittest
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from time import time
from unittest.mock import patch

from tests import wp08e_preparation as p
from tests.unit.test_wp08e_advisory import harness, sample, block_network


def fixture(scope):
    message = dict(type="message", role="assistant", status="completed",
                   content=[dict(type="output_text", text=p.canonical(sample(scope)).decode())])
    body = dict(model=p.MODEL, service_tier="default", id="simulated", status="completed",
                usage=dict(input_tokens=1000, output_tokens=500, total_tokens=1500), output=[message])
    return p.Reply(p.canonical(body), 100, "fixture")


class Preparation(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.packets, self.plan = harness()
        self.before = self.packets.copy()
        self.socket = self.enterContext(patch.object(socket, "socket", side_effect=AssertionError))
        self.reader = self.enterContext(patch.object(p.inputs, "read_packet",
            side_effect=lambda root, digest, exp: self.packets[exp]))
        self.batch = p.Batch(self.root, self.plan)
        self.ticket = p.Simulation(self.batch.batch, int(time()) + 300, account_ok=True)
        self.replies = tuple(fixture(b.experiment) for b in self.plan)

    def tearDown(self):
        self.socket.assert_not_called()
        self.assertEqual(self.before, self.packets)

    def simulate(self, first=None):
        return self.batch.simulate(self.ticket, replies=(first or self.replies[0], *self.replies[1:]),
                                   bounds=(2000,) * 5)

    def failure(self, first, status="rejected"):
        index = self.batch.inspect(self.simulate(first))
        self.assertEqual(index["slots"], ["complete"] * 10 + [status] + ["not_run"] * 4)
        self.assertIn("11/reservation.json", index["files"])
        end = json.loads((self.root / "11/end.json").read_bytes())
        self.assertEqual(end["fallback"], "current_review_only")
        self.assertFalse((self.root / "12").exists())
        with self.assertRaises(FileExistsError):
            self.simulate()
        self.assertEqual((self.root / "11/input.json").read_bytes(), self.before["unit"])

    def change(self, **kw):
        return replace(self.replies[0], body=p.canonical(dict(json.loads(self.replies[0].body), **kw)))

    def test_default_deny(self):
        self.assertEqual(p.AUTHORIZED_NANOS, 0)
        for ticket in (None, {}, replace(self.ticket, expires=0), replace(self.ticket, account_ok=False),
                       replace(self.ticket, model="other"), replace(self.ticket, retries=1),
                       replace(self.ticket, batch="other"), replace(self.ticket, maximum=0)):
            with self.assertRaises(PermissionError):
                self.batch.simulate(ticket)
        self.reader.assert_not_called()
        self.assertFalse(list(self.root.iterdir()))

    def test_formal_id_blocked(self):
        plan = tuple(replace(b, experiment=e) for b, e in zip(self.plan, p.inputs.VARIANTS))
        batch = p.Batch(self.root, plan)
        with self.assertRaises(PermissionError):
            batch.simulate(replace(self.ticket, batch=batch.batch))
        self.reader.assert_not_called()

    def test_request(self):
        packet = self.packets["unit"]
        body = p.request(packet)
        parsed = json.loads(body)
        self.assertEqual(parsed["input"].encode(), packet)
        self.assertEqual(parsed["instructions"], p.advisory.PROMPT)
        self.assertEqual(p.canonical(parsed["text"]["format"]["schema"]), p.advisory.SCHEMA)
        self.assertEqual(parsed["reasoning"], {"effort": "none"})
        self.assertEqual((parsed["store"], parsed["tools"], parsed["max_output_tokens"]), (False, [], 1200))
        for k, v in (("model", "other"), ("max_output_tokens", 1201), ("store", True)):
            with self.assertRaises(ValueError):
                p._post(p.canonical(dict(parsed, **{k:v})), packet, self.replies[0], "unit")
        with self.assertRaises(PermissionError):
            p._post(body, packet, None, "unit")

    def test_token_bounds(self):
        self.assertEqual(p.input_bound([373,420,308,1201], 2799), 4000)
        for maximum in (None, False, -1, 2800):
            with self.assertRaises(ValueError):
                p.input_bound([373,420,308,1201], maximum)
        with self.assertRaises(ValueError):
            self.batch.simulate(self.ticket, replies=self.replies, bounds=(4001,) * 5)
        self.reader.assert_not_called()

    def test_limits(self):
        self.assertEqual(p.cost(4000, 1200), 8400000)
        self.assertEqual(p.LIMIT, 42000000)
        self.assertEqual(p.reserve(4, 33600000, 180000, 4000), 8400000)
        for args in ((5,42000000,0,1),(4,33600001,0,1),(4,33600000,180001,1),(0,0,0,0)):
            with self.assertRaises(ValueError):
                p.reserve(*args)

    def test_timeout(self):
        self.failure(replace(self.replies[0], elapsed_ms=45000), "timeout")

    def test_unknown_usage(self):
        self.failure(self.change(usage=None), "usage_unknown")

    def test_input_over_bound(self):
        self.failure(self.change(usage=dict(input_tokens=2001,output_tokens=1,total_tokens=2002)), "usage_unknown")

    def test_output_over_cap(self):
        self.failure(self.change(usage=dict(input_tokens=1,output_tokens=1201,total_tokens=1202)), "usage_unknown")

    def test_wrong_snapshot(self):
        self.failure(self.change(model="other"))

    def test_malformed(self):
        self.failure(replace(self.replies[0], body=b"{"), "usage_unknown")

    def test_incomplete(self):
        self.failure(self.change(status="incomplete"))

    def test_http_failure(self):
        self.failure(replace(self.replies[0], http_status=429))

    def test_unsafe(self):
        self.failure(replace(self.replies[0], body=self.replies[0].body.replace(b"Desk reports", b"Submit")))

    def test_foreign(self):
        self.failure(self.replies[1])

    def test_stale(self):
        self.reader.side_effect = [self.packets["unit"], ValueError("sensitive")]
        index = self.batch.inspect(self.simulate())
        self.assertEqual(index["slots"], ["rejected"] + ["not_run"] * 14)
        self.assertNotIn(b"sensitive", (self.root / "1/end.json").read_bytes())

    def test_wrong_packet(self):
        self.reader.side_effect = None
        self.reader.return_value = self.packets["second"]
        self.assertEqual(self.batch.inspect(self.simulate())["slots"][0], "rejected")

    def test_interrupted(self):
        with patch.object(p, "_post", side_effect=KeyboardInterrupt) as post:
            with self.assertRaises(KeyboardInterrupt):
                self.simulate()
            post.assert_called_once()
        self.assertTrue((self.root / "11/reservation.json").exists())
        with self.assertRaises(FileExistsError):
            self.simulate()
        pin = self.batch.freeze()
        self.assertEqual(self.batch.inspect(pin)["slots"][10:], ["interrupted"] + ["not_run"] * 4)

    def test_no_dispatch_on_reservation_failure(self):
        def fail(path, raw):
            if path.name == "reservation.json":
                raise OSError()
            p.inputs.save(path, raw)
        with patch.object(p, "save", side_effect=fail), patch.object(p, "_post") as post:
            pin = self.simulate()
            post.assert_not_called()
        self.assertEqual(self.batch.inspect(pin)["slots"][10], "rejected")

    def test_tamper(self):
        pin = self.simulate()
        (self.root / "11/final.bin").write_bytes(b"changed")
        with self.assertRaises(ValueError):
            self.batch.inspect(pin)

    def test_prior_damage_blocks_next_call(self):
        original = p._post
        def damage(*args):
            (self.root / "1/view.json").write_bytes(b"damage")
            return original(*args)
        with patch.object(p, "_post", side_effect=damage) as post:
            with self.assertRaises(ValueError):
                self.simulate()
            post.assert_called_once()
        self.assertFalse((self.root / "12").exists())

    def test_incorrect_tier(self):
        self.failure(self.change(service_tier="priority"))

    def test_refusal(self):
        self.failure(self.change(output=[dict(type="message", role="assistant", status="completed",
                                             content=[dict(type="refusal")])]))

    def test_terminal_interruption(self):
        def fail(path, raw):
            if path.name == "end.json" and path.parent.name == "11":
                raise OSError()
            p.inputs.save(path, raw)
        with patch.object(p, "save", side_effect=fail), self.assertRaises(OSError):
            self.simulate()
        pin = self.batch.freeze()
        self.assertEqual(p.Batch.reopen(self.root, pin)["slots"][10], "interrupted")
        with self.assertRaises(FileExistsError):
            self.simulate()

    def test_freeze_restart(self):
        with patch.object(p, "_post", wraps=p._post) as post:
            pin = self.simulate()
            self.assertEqual(post.call_count, 5)
        index = self.batch.inspect(pin)
        self.assertEqual(index["slots"], ["complete"] * 15)
        expected = {"batch.json"}
        for slot in range(1, 16):
            names = {"start.json", "input.json", "end.json"}
            names.update({"view.json"} if slot <= 10 else
                         {"request.json", "reservation.json", "metadata.json", "final.bin", "citations.json"})
            expected.update(f"{slot}/{name}" for name in names)
        self.assertEqual(set(index["files"]), expected)
        for n in range(5):
            for number in (2*n+1, 2*n+2, 11+n):
                self.assertEqual(index["files"][f"{number}/input.json"], self.plan[n].packet_sha256)
            end = json.loads((self.root / str(11+n) / "end.json").read_bytes())
            self.assertEqual(end["simulated_nanos"], 3000000)
        result = subprocess.run([sys.executable, "-B", "-m", __name__, str(self.root), pin],
                                capture_output=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(index, self.batch.inspect(pin))
        with self.assertRaises(FileExistsError):
            self.simulate()


if __name__ == "__main__":
    sys.addaudithook(block_network)
    with patch.object(p.Batch, "simulate", side_effect=SystemExit(91)), \
            patch.object(p, "_post", side_effect=SystemExit(92)), \
            patch.object(p.inputs, "read_packet", side_effect=SystemExit(93)):
        result = p.Batch.reopen(Path(sys.argv[1]), sys.argv[2])
        assert result["slots"] == ["complete"] * 15
