"""Offline pilot. Synthetic records, dummy secret and injected HTTP only."""
import json
import unittest
from dataclasses import replace
from hashlib import sha256
from unittest.mock import patch

from backend import investigations as states, traceability as trace
from backend.agents import a03_runtime, a04_runtime, a04_grounding as g, a04_openai as api
from backend.tools import documents
from tests.integration import test_a03_runtime as fixtures
from tests.integration.test_a04_runtime import finding, TEXT
from tests.unit.test_a04_grounding import A, candidate, page

DUMMY = "dummy-offline-secret"


def envelope():
    return dict(object="response", id="resp_mock", model=api.MODEL, status="completed",
                store=False, service_tier="default",
                usage=dict(input_tokens=2000, output_tokens=400, total_tokens=2400,
                           input_tokens_details=dict(cached_tokens=500, cache_write_tokens=1000),
                           output_tokens_details=dict(reasoning_tokens=100)),
                output=[dict(type="message", role="assistant", status="completed",
                             content=[dict(type="output_text", text=candidate(finding()).model_dump_json())])])


class PilotTests(unittest.TestCase):
    def setUp(self):
        base = fixtures.AuthorizationRuntime()
        self.addCleanup(base.doCleanups)
        base.setUp()
        base.fixture("""UPDATE claims SET claim_id='CLM-002';
                        UPDATE remittances SET claim_id='CLM-002';""")
        base.document().return_value = documents.Extraction("ok", (page(text=TEXT),))
        self.enterContext(patch.dict(g._SHA256, {A: sha256(b"").hexdigest().upper()}))
        self.key = base.base.create("CLM-002").investigation_id
        self.prior = a03_runtime.run_a03(self.key, expected_version=1, claim_id="CLM-002")
        a04_runtime.initialize()
        self.calls = []
        self.count = 2000
        self.status = 200
        self.response = envelope()
        self.failure = None
        self.enterContext(patch.object(api.http.client, "HTTPSConnection", side_effect=AssertionError("network")))

    def post(self, path, body, key, correlation):
        self.assertEqual(key, DUMMY)
        self.calls.append((path, json.loads(body), correlation))
        if path == api.COUNT:
            return 200, json.dumps(dict(object="response.input_tokens", input_tokens=self.count)).encode()
        if self.failure:
            raise self.failure
        return self.status, json.dumps(self.response).encode()

    def execute(self, **kwargs):
        self.adapter = api.OpenAIPilot(**({"mock_http": self.post, "dummy_key": DUMMY} | kwargs))
        self.run = a04_runtime.run_a04(self.key, expected_version=2, a03_result_id=self.prior.result_id,
                                       a03_invocation_id=self.prior.result.invocation_id, simulation=self.adapter)
        return self.run.result

    def test_success(self):
        r = self.execute()
        self.assertEqual((r.outcome, r.verification_status, r.grounding), ("candidate", "unverified", "supported"))
        self.assertEqual(r.suggested_next_step, "human_verification")
        self.assertEqual([c[0] for c in self.calls], [api.COUNT, api.CREATE])
        pre, wire = [c[1] for c in self.calls]
        self.assertEqual(pre, {k: wire[k] for k in pre})
        self.assertNotIn("max_output_tokens", pre)
        self.assertNotIn("previous_response_id", wire)
        self.assertNotIn("conversation", wire)
        self.assertEqual((wire["store"], wire["tools"], wire["model"], wire["service_tier"],
                          wire["max_output_tokens"]), (False, [], "gpt-6.1-terra", "default", 4000))
        fmt = wire["text"]["format"]
        self.assertTrue(fmt["strict"])
        for node in [fmt["schema"], *fmt["schema"]["$defs"].values()]:
            self.assertEqual(set(node["required"]), set(node["properties"]))
            self.assertFalse(node["additionalProperties"])
        a04_runtime.initialize()
        saved = a04_runtime.get_execution(self.key, version=3, invocation_id=r.invocation_id)
        self.assertEqual(saved, self.run)
        attempt, = saved.attempts
        record = attempt.provider_record
        self.assertEqual(record["mode"], "mock")
        self.assertEqual(record["reserved_nanos"], 35_000_000)
        self.assertEqual(record["calculated_nanos"], 3775000)
        self.assertEqual(record["exchanges"][1]["response"], json.dumps(self.response))
        self.assertNotIn(DUMMY, saved.model_dump_json())
        events = trace.timeline(self.key, saved.run_id)
        self.assertNotIn(TEXT, str(events))
        self.assertNotIn(DUMMY, str(events))
        self.assertEqual({e.model_name for e in events if e.kind == "model"}, {"mock." + api.MODEL})
        self.assertEqual({e.agent_id for e in events}, {"A03", "A04"})

    def test_no_grant(self):
        self.assertEqual(self.execute(mock_http=None, dummy_key=None).error_code, "authorization_required")
        self.assertEqual(self.execute(dummy_key=None).error_code, "missing_credentials")
        self.assertEqual(self.calls, [])

    def test_policy(self):
        for changes in [dict(provider="other"), dict(model="other"), dict(purpose="other"),
                        dict(retries=1), dict(calls=2), dict(write_rate=1), dict(max_output=5000)]:
            self.assertEqual(self.execute(policy=replace(api.POLICY, **changes)).error_code, "invalid_configuration")
        self.assertEqual(self.execute(remaining_nanos=api.RESERVE-1).error_code, "insufficient_budget")
        self.assertFalse(self.calls)

    def test_token_limit(self):
        self.count = 12001
        self.assertEqual(self.execute().error_code, "token_limit")
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.execute().error_code, "authorization_consumed")
        self.assertEqual(len(self.calls), 1)

    def test_timeout(self):
        self.failure = TimeoutError(DUMMY)
        self.assertEqual(self.execute().error_code, "timeout")
        self.assertIsNone(self.run.attempts[0].usage)
        self.assertIsNone(self.run.attempts[0].provider_record["calculated_nanos"])
        self.assertNotIn(DUMMY, self.run.model_dump_json())
        states.initialize()
        self.assertEqual(self.execute().error_code, "authorization_consumed")
        self.assertEqual(len(self.calls), 2)

    def test_connection(self):
        self.failure = ConnectionError(DUMMY)
        self.assertEqual(self.execute().error_code, "connection_failure")
        self.assertEqual(len(self.calls), 2)

    def test_rate(self):
        self.status = 429
        self.assertEqual(self.execute().error_code, "rate_limit")
        self.assertEqual(len(self.calls), 2)

    def test_invalid_credentials(self):
        self.status = 401
        self.assertEqual(self.execute().error_code, "invalid_credentials")

    def test_redaction(self):
        self.response["error"] = DUMMY
        self.assertEqual(self.execute().error_code, "credential_echo")
        self.assertNotIn(DUMMY, self.run.model_dump_json())

    def test_wrong_model(self):
        self.response["model"] = "other"
        self.assertEqual(self.execute().error_code, "invalid_envelope")
        self.assertIsNone(self.run.attempts[0].provider_record["calculated_nanos"])

    def test_unexpected_tool(self):
        self.response["output"].append({"type": "function_call"})
        self.assertEqual(self.execute().error_code, "invalid_envelope")
        self.assertIsNone(self.run.saved_version)

    def test_invalid_count(self):
        self.count = True
        self.assertEqual(self.execute().error_code, "invalid_count")
        self.assertEqual(len(self.calls), 1)

    def test_wrong_scope(self):
        self.response["output"][0]["content"][0]["text"] = candidate(finding("DOC-002"),
                                                                       key="DOC-002").model_dump_json()
        self.assertEqual(self.execute().error_code, "wrong_document")

    def test_grounding(self):
        self.response["output"][0]["content"][0]["text"] = candidate(finding(text="fabricated")).model_dump_json()
        r = self.execute()
        self.assertEqual((r.outcome, r.verification_status), ("unsupported_interpretation", "unverified"))

    def test_preflight_timeout(self):
        def timeout(*args):
            raise TimeoutError
        self.assertEqual(self.execute(mock_http=timeout).error_code, "timeout")
        self.assertEqual(self.execute().error_code, "authorization_consumed")
        self.assertFalse(self.calls)

    def test_count_mismatch(self):
        self.count = 1999
        self.assertEqual(self.execute().error_code, "invalid_usage")
        self.assertIsNone(self.run.attempts[0].provider_record["calculated_nanos"])

    def test_refusal(self):
        self.response["output"][0]["content"] = [{"type": "refusal"}]
        self.assertEqual(self.execute().error_code, "refusal")
        self.assertIsNone(self.run.saved_version)

    def test_truncated(self):
        self.response["status"] = "incomplete"
        self.assertEqual(self.execute().error_code, "incomplete")

    def test_malformed(self):
        self.response["output"][0]["content"][0]["text"] = "{"
        self.assertEqual(self.execute().error_code, "malformed_json")

    def test_invalid_schema(self):
        self.response["output"][0]["content"][0]["text"] = "{}"
        self.assertEqual(self.execute().error_code, "invalid_schema")

    def test_missing_usage(self):
        del self.response["usage"]
        self.assertEqual(self.execute().error_code, "invalid_usage")
        self.assertIsNone(self.run.saved_version)

    def test_bad_usage(self):
        self.response["usage"]["output_tokens"] = True
        self.assertEqual(self.execute().error_code, "invalid_usage")

    def test_limits_and_price(self):
        usage = self.response["usage"]
        for key, value in [("input_tokens", 1999), ("output_tokens", 4001), ("total_tokens", 2)]:
            with self.assertRaises(ValueError):
                api._usage(usage | {key: value}, 2000, 10)
        usage.update(input_tokens=12000, output_tokens=4000, total_tokens=16000,
                     input_tokens_details=dict(cached_tokens=0, cache_write_tokens=12000))
        self.assertEqual(api._usage(usage, 12000, 10)[1], api.RESERVE)


if __name__ == "__main__":
    f = PilotTests("test_success")
    try:
        f.setUp()
        result = f.execute()
        a, = f.run.attempts
        print("MOCK HTTP ONLY", a.request.model, a.request.prompt_version, "limits 12000 / 4000",
              "| count + interpretation", len(f.calls), "| reserved USD", api.RESERVE / 1e9)
        print("Simulated tokens", a.usage.input_tokens, a.usage.output_tokens,
              "| estimated USD", a.provider_record["calculated_nanos"] / 1e9,
              "|", result.outcome, result.grounding, result.verification_status)
        print("Replay", a04_runtime.attempts(f.key, result.invocation_id)[0].provider_record["mode"],
              "reservation accepted?", api._reserve("mock", result.invocation_id))
    finally:
        f.doCleanups()
