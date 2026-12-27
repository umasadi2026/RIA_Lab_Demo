"""Single-slot Responses adapter. Dispatch is confined to the WP07F batch context."""
import json
import re
from contextvars import ContextVar
from time import monotonic_ns
from uuid import uuid4

from backend import evaluation_budget as ledger, investigations as states
from . import a04_openai as api
from .a04_model import Attempt, Interpretation, Limits, Reply, _observer, _parse, _unique

# The CLI runs as __main__. Keep the shared binding in this single imported module.
_current = ContextVar("wp07f_batch", default=None)
_REVISION = "safe-final-v1"


def _safe_final(body, request, batch, count, elapsed):
    """Return only validated final text and selected scalar metadata. Never copy the envelope."""
    api._identity(body)
    if (not re.fullmatch(r"resp_[A-Za-z0-9_-]{1,128}", body["id"])
            or body["id"] in batch.responses or body.get("error") is not None
            or body.get("incomplete_details") is not None or "output_text" in body):
        raise api._Stop("invalid_envelope")
    raw = api._message(body)
    # The one final assistant message must terminate the output sequence.
    message = body["output"][-1]
    if (message["type"] != "message" or message.get("phase") not in (None, "final_answer")
            or message.keys() - {"type", "role", "status", "content", "phase", "id"}
            or ("id" in message and not re.fullmatch(r"msg_[A-Za-z0-9_-]{1,128}", message["id"]))):
        raise api._Stop("ambiguous_output")
    part = message["content"][0]
    if (part.keys() - {"type", "text", "annotations", "logprobs"}
            or part.get("annotations") not in (None, []) or part.get("logprobs") not in (None, [])):
        raise api._Stop("unsupported_content")
    if len(raw.encode()) > Limits().response_bytes:
        raise api._Stop("response_limit")
    item, error = _parse(raw, request)
    if error or item is None or json.loads(raw) != item.model_dump(mode="json"):
        raise api._Stop(error or "invalid_schema")
    if batch.secret_echo(raw, item.model_dump(mode="json")):
        raise api._Stop("credential_echo")
    try:
        data = body["usage"]
        usage, cost = api._usage(data, count, elapsed)
    except (KeyError, TypeError, ValueError, AttributeError):
        raise api._Stop("invalid_usage") from None
    if cost > api.RESERVE:
        raise api._Stop("invalid_usage")
    detail = data["input_tokens_details"]
    counters = dict(input_tokens=usage.input_tokens, output_tokens=usage.output_tokens,
                    total_tokens=data["total_tokens"], cached_tokens=detail["cached_tokens"],
                    cache_write_tokens=detail["cache_write_tokens"],
                    reasoning_tokens=data["output_tokens_details"]["reasoning_tokens"])
    safe = dict(revision=_REVISION, incomplete_provider_representation=True,
                prohibited_fields_excluded=True, reasoning_items_excluded=len(body["output"]) - 1,
                id=body["id"], model=body["model"], status=body["status"],
                service_tier=body["service_tier"], usage=counters, calculated_nanos=cost,
                assistant_text=raw)
    return safe, item, usage


class Evaluation(Interpretation):
    model = api.MODEL
    limits = Limits()

    def __init__(self, case, investigation):
        self.case = case
        self.investigation = investigation
        self._attempts = []

    def dispatch(self, request):
        batch = _current.get()
        observer = _observer.get()
        if not batch or not observer or not observer.prepared or self.attempts:
            return None, "authorization_required"
        doc, = observer.prepared.context()
        task = observer.prepared.task
        if (batch.slot != self.case or self.investigation != task.investigation_id
                or self.case.claim != task.claim_id or task.investigation_version != 3
                or self.case.document != request.document_id or request.model != api.MODEL
                or request.invocation_id != task.invocation_id or self.limits != Limits()
                or self.request(task.invocation_id, doc).payload != request.payload):
            return None, "unauthorized_scope"
        bodies = [json.dumps(b, ensure_ascii=False).encode() for b in api._bodies(request)]
        if any(len(b) > self.limits.request_bytes for b in bodies):
            return None, "request_rejected"
        batch.check()
        ledger.reserve(self.case)
        uid = uuid4()
        observer.start(request, uid, model_name=("mock." if batch.mock else "") + api.MODEL)
        started = monotonic_ns()
        record = dict(mode="mock" if batch.mock else "live", provider="OpenAI",
                      capture_revision=_REVISION, prohibited_fields_excluded=True,
                      reserved_nanos=api.RESERVE, calculated_nanos=None, exchanges=[])
        raw, usage, item, error = "", None, None, None
        try:
            for path, payload in zip((api.COUNT, api.CREATE), bodies):
                batch.check()
                state = states.get_state(self.investigation)
                if (state.investigation_version != 3 or state.evidence_version != 3
                        or state.claim_id != self.case.claim or state.status != "blocked"
                        or state.review_status != "none" or state.decision_id or state.recommendation_version
                        or not states.get_investigation(self.investigation).active):
                    raise api._Stop("stale_context")
                correlation = str(uuid4())
                kind = "count" if path == api.COUNT else "interpretation"
                entry = dict(path=path, client_request_id=correlation, request=payload.decode())
                record["exchanges"].append(entry)
                batch.save(kind + "-request", dict(entry=entry, attempt=str(uid),
                           invocation=str(task.invocation_id), request=str(request.request_id)))
                if path == api.COUNT:
                    ledger.consume_count(self.case)
                else:
                    ledger.consume_interpretation(self.case, model=api.MODEL, max_output=4000)
                status, data = batch.post(path, payload, correlation)
                if status != 200 or type(data) is not bytes or len(data) > api.MAX_BODY:
                    raise api._Stop("invalid_http_response")
                content = data.decode()
                body = json.loads(content, object_pairs_hook=_unique)
                if batch.secret_echo(content, body):
                    raise api._Stop("credential_echo")
                if path == api.COUNT:
                    if (set(body) != {"object", "input_tokens"} or body["object"] != "response.input_tokens"
                            or type(body["input_tokens"]) is not int):
                        raise api._Stop("invalid_count")
                    count = body["input_tokens"]
                    entry.update(http_status=status, response=content)
                    batch.save("count-response", dict(client_request_id=correlation, body=content))
                    ledger.record_count(self.case, count)
                else:
                    entry["http_status"] = status
            safe, item, usage = _safe_final(body, request, batch, count,
                                            (monotonic_ns() - started) // 1000000)
            batch.responses.add(safe["id"])
            record["calculated_nanos"] = safe["calculated_nanos"]
            raw = safe["assistant_text"]
            entry["response"] = safe
            batch.save("interpretation-response", dict(client_request_id=correlation, body=safe))
            ledger.record_usage(self.case, inputs=count, outputs=usage.output_tokens)
        except api._Stop as exc:
            error = exc.args[0]
        except TimeoutError:
            error = "timeout"
        except Exception:
            error = "exchange_failure"
        attempt = Attempt(request, uid, 1, Reply(raw), usage, error, record)
        self._attempts.append(attempt)
        observer.finish(attempt)
        return (None if error else item), error
