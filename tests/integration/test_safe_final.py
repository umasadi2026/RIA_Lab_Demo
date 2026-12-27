"""Offline safe-final-v1 custody checks. All responses and markers are synthetic."""
import io
import json
import logging
import os
import sqlite3
import unittest
from contextlib import closing, redirect_stderr, redirect_stdout
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from backend import evaluation_batch as batch
from backend.agents import a04_openai as api
from tests.integration.test_a04_openai import envelope
from tests.unit.test_a04_grounding import candidate, decision


class SafeFinal(unittest.TestCase):
    def setUp(self):
        self.marker = uuid4().hex
        self.dummy = uuid4().hex
        self.output = io.StringIO()
        self.enterContext(redirect_stdout(self.output))
        self.enterContext(redirect_stderr(self.output))
        handler = logging.StreamHandler(self.output)
        logging.getLogger().addHandler(handler)
        self.addCleanup(logging.getLogger().removeHandler, handler)
        for endpoint in ("socket.socket.connect", "http.client.HTTPSConnection"):
            guard = self.enterContext(patch(endpoint, side_effect=AssertionError("blocked")))
            self.addCleanup(guard.assert_not_called)
        self.enterContext(patch.object(batch, "os", SimpleNamespace(
            fsync=os.fsync, path=os.path, environ={"OPENAI_API_KEY": self.dummy})))
        # Exercise the real credential-echo predicate with a dummy-only environment.
        check = batch._Batch.secret_echo
        self.enterContext(patch.object(batch._Batch, "secret_echo",
            lambda _, text, body: check(SimpleNamespace(mock=False), text, body)))

    def assert_clean(self, data):
        for value in (self.marker, self.dummy):
            self.assertFalse(value.encode() in data)

    def exercise(self, change, *, accepted=False):
        calls, originals = [], {}

        def post(path, payload, correlation):
            source = json.loads(json.loads(payload)["input"])
            doc = source["document_id"]
            calls.append(path)
            if path == api.COUNT:
                return 200, b'{"object":"response.input_tokens","input_tokens":2000}'
            text = source["pages"][0]["text"].strip().splitlines()[0]
            item = candidate(decision(text, key=doc), key=doc, gaps=("Synthetic café / ☃",))
            raw = " \n" + json.dumps(item.model_dump(mode="json"), ensure_ascii=False,
                                     indent=2).replace(" / ", r" \/ ") + "\t\n"
            originals[doc] = raw
            body = envelope()
            body["id"] = "resp_" + doc
            body["output"][0]["content"][0]["text"] = raw
            body["metadata"] = {"private": self.marker}
            body["usage"]["input_tokens_details"]["ignored"] = self.marker
            body["output"].insert(0, dict(type="reasoning", summary=[{"text": self.marker}]))
            replacement = change(body)
            return 200, replacement if replacement is not None else json.dumps(body).encode()

        directory = TemporaryDirectory()
        with directory as temp:
            root = Path(temp) / "wp07f-mock-v1"
            receipt = batch.run_mock(directory, post)
            result = batch.inspect(root, receipt)
            self.assert_clean(self.output.getvalue().encode())
            for file in Path(temp).rglob("*"):
                if file.is_file():
                    self.assert_clean(file.read_bytes())
            original = json.loads((root / "DOC-002-original.json").read_bytes())["data"]
            attempt, = original["execution"]["attempts"]
            self.assertEqual(attempt["provider_record"]["capture_revision"], "safe-final-v1")
            saved = root / "DOC-002-interpretation-response.json"
            if not accepted:
                self.assertEqual(calls, [api.COUNT, api.CREATE])
                self.assertEqual([s["state"] for s in result["slots"].values()],
                                 ["incomplete", "unattempted", "unattempted"])
                self.assertFalse(saved.exists())
                self.assertFalse((root / "DOC-002-review.json").exists())
                self.assertEqual(attempt["reply"]["raw"], "")
                self.assertNotIn("response", attempt["provider_record"]["exchanges"][-1])
                self.assertEqual(original["phase"], "interpretation_unknown")
                return
            self.assertEqual(calls, [api.COUNT, api.CREATE] * 3)
            safe = json.loads(saved.read_bytes())["data"]["body"]
            self.assertEqual(safe["revision"], "safe-final-v1")
            self.assertTrue(safe["incomplete_provider_representation"])
            self.assertTrue(safe["prohibited_fields_excluded"])
            self.assertEqual(safe["reasoning_items_excluded"], 1)
            self.assertEqual(safe["assistant_text"].encode(), originals["DOC-002"].encode())
            self.assertEqual(attempt["reply"]["raw"], originals["DOC-002"])
            self.assertEqual(safe["calculated_nanos"], 3775000)
            self.assertEqual(safe["usage"]["reasoning_tokens"], 100)
            self.assertEqual(safe["usage"]["total_tokens"], 2400)
            self.assertNotIn("output", safe)
            execution = original["execution"]
            self.assertEqual(execution["result"]["grounding"], "supported")
            self.assertEqual(execution["result"]["verification_status"], "unverified")
            self.assertEqual(execution["result"]["interpretations"][0], json.loads(originals["DOC-002"]))
            source, = execution["sources"]
            self.assertEqual(source["pdf_sha256"].upper(), json.loads(
                (root / "start.json").read_bytes())["data"]["pins"][source["logical_path"]])
            self.assertEqual(original["versions"][-1]["investigation_version"], 4)
            self.assertTrue(execution["result"]["gaps"])
            self.assertEqual(attempt["provider_record"]["exchanges"][-1]["response"], safe)
            pages = json.loads(attempt["request"]["payload"])["untrusted_document"]["pages"]
            self.assertEqual(source["page_hashes"], [[p["number"], sha256(p["text"].encode()).hexdigest()]
                                                     for p in pages])
            self.assertEqual(original["versions"][-1]["evidence_version"], 4)
            self.assertEqual([s["state"] for s in result["slots"].values()], ["review_pending"] * 3)
            with closing(sqlite3.connect((root / "investigations.db").as_uri() + "?mode=ro", uri=True)) as db:
                self.assertEqual(db.execute("SELECT count(*) FROM document_decisions").fetchone(), (0,))
                self.assertEqual(db.execute("SELECT count(*) FROM document_requests").fetchone(), (3,))
            saved.write_bytes(b"{}")
            with self.assertRaises(ValueError):
                batch.inspect(root, receipt)

    def test_reasoning_variants(self):
        for fields in (dict(content=[{"text": self.marker}]), dict(summary=[{"text": self.marker}]),
                       dict(encrypted_content=self.marker),
                       dict(content=[self.marker], summary=[self.marker], encrypted_content=self.marker),
                       dict(content=[], summary=[], encrypted_content=None)):
            with self.subTest(fields=tuple(fields)):
                def replace(body):
                    body["output"][0] = dict(type="reasoning", **fields)
                self.exercise(replace, accepted=True)

    def test_final_structure(self):
        for change in (lambda b: b.update(output=b["output"][:1]),
                       lambda b: b["output"].append(b["output"][1]),
                       lambda b: b["output"].insert(0, dict(type="unknown")),
                       lambda b: b["output"][1].update(role="user"),
                       lambda b: b["output"][1].update(status="incomplete"),
                       lambda b: b["output"][1].update(content=[dict(type="refusal", refusal=self.marker)]),
                       lambda b: b["output"][1]["content"][0].update(reasoning=self.marker)):
            self.exercise(change)

    def test_invalid_identity_or_status(self):
        for change in (dict(id="resp_"), dict(model="other"), dict(status="incomplete"),
                       dict(incomplete_details={"reason": self.marker}), dict(store=True)):
            self.exercise(lambda body: body.update(change))

    def test_conflicting_final(self):
        self.exercise(lambda body: body.update(output_text=self.marker))
        self.exercise(lambda body: body["output"][1].update(phase="commentary"))
        self.exercise(lambda body: body["output"][1].update(id="unexpected"))

    def test_invalid_usage(self):
        for usage in (None, {}, dict(total_tokens=2401), dict(input_tokens=1999),
                      dict(output_tokens_details=dict(reasoning_tokens=401))):
            def change(body):
                body["usage"] = body["usage"] | usage if usage else usage
            self.exercise(change)

    def test_malformed_or_duplicate(self):
        self.exercise(lambda b: b"{")
        self.exercise(lambda b: b'{"id":"resp_extra",' + json.dumps(b).encode()[1:])
        for raw in ("{}", "{", '{"outcome":"a","outcome":"b"}', "x" * 32769):
            self.exercise(lambda b: b["output"][1]["content"][0].update(text=raw))

    def test_echo_and_size(self):
        self.exercise(lambda b: b.update(metadata=self.dummy))
        self.exercise(lambda b: b"x" * (api.MAX_BODY + 1))

    def test_nested_secret_escape(self):
        def inject(body):
            part = body["output"][1]["content"][0]
            part["text"] = part["text"].replace("Synthetic", "".join("\\u%04x" % ord(x) for x in self.dummy))
        self.exercise(inject)
