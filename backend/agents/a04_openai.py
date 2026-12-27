"""Single-use DOC-001 Responses pilot. Live approval is deliberately absent in E.1."""
import http.client
import json
import os
from dataclasses import dataclass
from time import monotonic_ns
from uuid import uuid4

from backend import investigations as states
from backend.contracts.a04 import DocumentInterpretation
from .a04_model import Attempt, Interpretation, Limits, Reply, Usage, _observer, _parse, _unique

MODEL = "gpt-6.1-terra"
COUNT = "/v1/responses/input_tokens"
CREATE = "/v1/responses"
TIMEOUT = 60
MAX_BODY = 262144
_LIVE_APPROVED = False


@dataclass(frozen=True)
class Policy:
    provider: str = "OpenAI"
    model: str = MODEL
    purpose: str = "WP07E.2 CLM-002 DOC-001 initial interpretation"
    max_input: int = 12000
    max_output: int = 4000
    calls: int = 1
    retries: int = 0
    # Nano-USD per token, standard short context, default 30-minute cache.
    input_rate: int = 1000
    write_rate: int = 1250
    read_rate: int = 50
    output_rate: int = 5000


POLICY = Policy()
RESERVE = POLICY.max_input * POLICY.write_rate + POLICY.max_output * POLICY.output_rate
CEILING = 250_000_000


def credential_error(value: str | None) -> str | None:
    """Local format check only. Never transform or report the supplied value."""
    if value is None:
        return "missing_credentials"
    if (not isinstance(value, str) or not value or value.isspace()
            or not value.isascii() or not value.isprintable()):
        return "invalid_credential_format"
    return None


def _schema():
    def convert(node):
        if isinstance(node, list):
            return [convert(x) for x in node]
        if not isinstance(node, dict):
            return node
        # Local Pydantic validation retains all omitted wire constraints.
        out = {k: convert(v) for k, v in node.items() if k not in
               ("title", "default", "minLength", "maxLength", "pattern", "exclusiveMinimum", "minItems")}
        if "const" in out:
            out["enum"] = [out.pop("const")]
        if "properties" in out:
            out.update(required=list(out["properties"]), additionalProperties=False)
        return out
    return convert(DocumentInterpretation.model_json_schema())


def _bodies(request):
    context = json.loads(request.payload)
    common = dict(model=MODEL, instructions=context["instructions"],
                  input=json.dumps(context["untrusted_document"], ensure_ascii=False),
                  tools=[], text={"format": dict(type="json_schema", name="DocumentInterpretation",
                                                strict=True, schema=_schema())})
    return common, dict(common, max_output_tokens=POLICY.max_output, store=False,
                        service_tier="default", truncation="disabled", stream=False)


def _https(path, body, key, correlation):
    """One fixed-origin POST, no redirect, continuation or automatic retry."""
    if not _LIVE_APPROVED or path not in (COUNT, CREATE):
        raise PermissionError("Live pilot disabled")
    conn = http.client.HTTPSConnection("api.openai.com", timeout=TIMEOUT)
    try:
        conn.request("POST", path, body, {"Authorization": "Bearer " + key,
                                         "Content-Type": "application/json",
                                         "X-Client-Request-Id": correlation})
        response = conn.getresponse()
        return response.status, response.read(MAX_BODY + 1)
    finally:
        conn.close()


def _reserve(mode, request_id):
    # Consume before even the count call. A crash, rejection or timeout cannot release it.
    with states._transaction(write=True) as db:
        db.execute("""CREATE TABLE IF NOT EXISTS openai_pilot (
            pilot TEXT PRIMARY KEY, request_id TEXT UNIQUE NOT NULL, reserved_nanos INTEGER NOT NULL
        ) STRICT""")
        return db.execute("INSERT OR IGNORE INTO openai_pilot VALUES (?,?,?)",
                          ("E2-" + mode, str(request_id), RESERVE)).rowcount == 1


def _amount(value):
    if type(value) is not int or value < 0:
        raise ValueError
    return value


def _usage(data, count, latency):
    inputs = _amount(data["input_tokens"])
    outputs = _amount(data["output_tokens"])
    details = data["input_tokens_details"]
    reads, writes = _amount(details["cached_tokens"]), _amount(details["cache_write_tokens"])
    split = details.get("cache_write_tokens_details")
    if split is not None and (_amount(split["ttl_12h_tokens"]) or _amount(split["ttl_30m_tokens"]) != writes):
        raise ValueError
    reasoning = _amount(data["output_tokens_details"]["reasoning_tokens"])
    if (inputs != count or reads + writes > inputs or outputs > POLICY.max_output
            or reasoning > outputs or _amount(data["total_tokens"]) != inputs + outputs):
        raise ValueError
    cost = ((inputs - reads - writes) * POLICY.input_rate + reads * POLICY.read_rate
            + writes * POLICY.write_rate + outputs * POLICY.output_rate)
    return Usage(input_tokens=inputs, output_tokens=outputs, latency_ms=latency), cost


class _Stop(Exception):
    pass


def _identity(body):
    if (body["object"] != "response" or body["model"] != MODEL or body["service_tier"] != "default"
            or not isinstance(body["id"], str) or not body["id"].startswith("resp_")
            or body.get("error") or body.get("store") is not False):
        raise _Stop("invalid_envelope")


def _message(body):
    if body["status"] != "completed" or body.get("incomplete_details"):
        raise _Stop("incomplete")
    if not isinstance(body["output"], list):
        raise _Stop("invalid_envelope")
    messages = [x for x in body["output"] if x["type"] != "reasoning"]
    if len(messages) != 1 or messages[0]["type"] != "message":
        raise _Stop("invalid_envelope")
    m = messages[0]
    if m["role"] != "assistant" or m["status"] != "completed" or len(m["content"]) != 1:
        raise _Stop("invalid_envelope")
    part = m["content"][0]
    if part["type"] == "refusal":
        raise _Stop("refusal")
    if part["type"] != "output_text" or type(part["text"]) is not str:
        raise _Stop("invalid_envelope")
    return part["text"]


class OpenAIPilot(Interpretation):
    """Only injected mock HTTP is enabled. Use the governed runtime for durable custody."""
    model = MODEL
    limits = Limits()

    def __init__(self, *, mock_http=None, dummy_key=None, policy=POLICY, remaining_nanos=CEILING):
        self._mock = mock_http
        self._dummy = dummy_key
        self.policy = policy
        self.remaining = remaining_nanos
        self._attempts = []

    def dispatch(self, request):
        observer = _observer.get()
        if self._mock is None and not _LIVE_APPROVED:
            return None, "authorization_required"
        if not observer or not observer.prepared:
            return None, "runtime_required"
        prepared = observer.prepared
        if (prepared.task.claim_id != "CLM-002" or len(prepared.documents) != 1
                or request.document_id != "DOC-001" or request.invocation_id != prepared.task.invocation_id
                or self.request(request.invocation_id, prepared.context()[0]).payload != request.payload):
            return None, "unauthorized_scope"
        if (type(self.policy) is not Policy or self.policy != POLICY or request.model != MODEL
                or any(type(getattr(self.policy, k)) is not type(v) for k, v in vars(POLICY).items())
                or self.limits != Limits() or self.attempts):
            return None, "invalid_configuration"
        if type(self.remaining) is not int or not RESERVE <= self.remaining <= CEILING:
            return None, "insufficient_budget"
        mock = self._mock is not None
        key = self._dummy if mock else os.environ.get("OPENAI_API_KEY")
        if problem := credential_error(key):
            return None, problem
        bodies = [json.dumps(b, ensure_ascii=False).encode() for b in _bodies(request)]
        if any(len(b) > self.limits.request_bytes or key.encode() in b for b in bodies):
            return None, "request_rejected"
        mode = "mock" if mock else "live"
        if not _reserve(mode, request.request_id):
            return None, "authorization_consumed"
        uid = uuid4()
        observer.start(request, uid, model_name=("mock." if mock else "") + MODEL)
        started = monotonic_ns()
        record = dict(mode=mode, provider="OpenAI", reserved_nanos=RESERVE, calculated_nanos=None,
                      billing="simulated" if mock else "unknown", exchanges=[])
        raw, usage, item, error = "", None, None, None
        count = None
        try:
            for path, payload in zip((COUNT, CREATE), bodies):
                correlation = str(uuid4())
                exchange = dict(path=path, client_request_id=correlation, request=payload.decode())
                record["exchanges"].append(exchange)
                status, data = (self._mock if mock else _https)(path, payload, key, correlation)
                exchange["http_status"] = status
                if len(data) > MAX_BODY:
                    raise _Stop("response_limit")
                if key.encode() in data:
                    raise _Stop("credential_echo")
                content = data.decode()
                if status != 200:
                    # Never archive arbitrary HTTP diagnostics or reflected headers.
                    raise _Stop({401: "invalid_credentials", 403: "invalid_credentials",
                                 429: "rate_limit"}.get(status, "http_error"))
                exchange["response"] = content
                body = json.loads(content, object_pairs_hook=_unique)
                if key in json.dumps(body, ensure_ascii=False):
                    del exchange["response"]
                    raise _Stop("credential_echo")
                if path == COUNT:
                    if body["object"] != "response.input_tokens":
                        raise _Stop("invalid_count")
                    count = body.get("input_tokens")
                    if type(count) is not int:
                        raise _Stop("invalid_count")
                    if not 0 < count <= POLICY.max_input:
                        raise _Stop("token_limit")
            _identity(body)
            try:
                usage, cost = _usage(body["usage"], count, (monotonic_ns() - started) // 1_000_000)
                record["calculated_nanos"] = cost
            except (KeyError, TypeError, ValueError, AttributeError):
                error = "invalid_usage"
            raw = _message(body)
            if key in raw:
                del exchange["response"]
                raw = ""
                raise _Stop("credential_echo")
            if len(raw.encode()) > self.limits.response_bytes:
                raise _Stop("response_limit")
            if not error:
                item, error = _parse(raw, request)
                if item and json.loads(raw) != item.model_dump(mode="json"):
                    item, error = None, "invalid_schema"
        except _Stop as exc:
            error = exc.args[0]
        except TimeoutError:
            error = "timeout"
        except (OSError, http.client.HTTPException):
            error = "connection_failure"
        except (KeyError, TypeError, ValueError, IndexError, AttributeError, RecursionError):
            error = "invalid_envelope"
        attempt = Attempt(request, uid, 1, Reply(raw), usage, error, record)
        self._attempts.append(attempt)
        observer.finish(attempt)
        return item, error
