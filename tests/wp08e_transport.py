"""One Responses POST. Only the verified host starts the isolated worker."""
import http.client
import multiprocessing as mp
from threading import Timer
from time import monotonic_ns, time

from backend.tools.supplemental_notes import _decode
from tests.wp08e_preparation import MODEL, TIMEOUT_MS, Reply, _final, require


def _exchange(connection, body, attempt, key):
    # http.client performs neither redirect following nor SDK retries.
    try:
        connection.request("POST", "/v1/responses", body, {
            "Content-Type": "application/json", "Authorization": "Bearer " + key,
            "X-Client-Request-Id": attempt})
        reply = connection.getresponse()
        return reply.status, reply.getheader("x-request-id"), reply.read(262145)
    finally:
        connection.close()


def _worker(pipe):
    # No key in command line, environment, files or error reports.
    try:
        require(mp.parent_process() is not None)
        body, attempt, key, deadline = pipe.recv()
        left = (deadline - monotonic_ns()) / 1e9
        require(0 < left <= TIMEOUT_MS / 1000)
        result = _exchange(http.client.HTTPSConnection("api.openai.com", timeout=left),
                           body, attempt, key)
        pipe.send(result)
    except BaseException:
        pipe.send(None)
    finally:
        pipe.close()


def _once(slot, body, attempt, key):
    # Spawned process covers blocked DNS, TLS, sends, slow reads and cancellation.
    from tests.wp08e_execution import consume
    expires = consume(slot, body, attempt)
    began = monotonic_ns()
    deadline = began + min(TIMEOUT_MS * 1000000, int((expires-time())*1e9))
    ctx = mp.get_context("spawn")
    host, child = ctx.Pipe()
    worker = ctx.Process(target=_worker, args=(child,), daemon=True)
    require(began < deadline <= began + TIMEOUT_MS * 1_000_000)
    return _wait(worker, host, child, body, attempt, key, began, deadline)


def _wait(worker, host, child, body, attempt, key, began, deadline):
    watchdog = None
    try:
        worker.start()
        child.close()
        watchdog = Timer(max(0, (deadline - monotonic_ns()) / 1e9), worker.kill)
        watchdog.start()
        if monotonic_ns() >= deadline:
            raise TimeoutError()
        host.send((body, attempt, key, deadline))
        if not host.poll(max(0, (deadline - monotonic_ns()) / 1e9)):
            raise TimeoutError()
        result = host.recv()
        end = monotonic_ns()
        if end >= deadline:
            raise TimeoutError()
        require(result is not None)
        status, rid, raw = result
        return Reply(raw, (end - began + 999999) // 1000000, rid, status)
    except (EOFError, OSError):
        if monotonic_ns() >= deadline:
            raise TimeoutError() from None
        raise
    finally:
        if watchdog is not None:
            watchdog.cancel()
            watchdog.join()
        host.close()
        child.close()
        if worker.pid is not None:
            if worker.is_alive():
                worker.kill()
            worker.join()
            worker.close()


def reconcile(reply):
    """Calculate usage even for refusals and incomplete output, before release checks."""
    require(reply.http_status == 200 and len(reply.body) <= 262144)
    obj = _decode(reply.body)
    require(obj["model"] == MODEL and obj["service_tier"] == "default")
    usage = obj["usage"]
    a, b = usage["input_tokens"], usage["output_tokens"]
    cached = usage["input_tokens_details"]["cached_tokens"]
    require(all(type(v) is int and v >= 0 for v in (a, b, cached, usage["total_tokens"]))
            and cached <= a and a > 0 and usage["total_tokens"] == a + b)
    # Nano-USD, standard global text, including all reasoning output.
    charge = 750 * (a - cached) + 75 * cached + 4500 * b
    return obj, dict(input_tokens=a, output_tokens=b, cached_tokens=cached, nanos=charge)


def final_text(obj):
    require(obj["store"] is False and obj["tools"] == [] and obj["max_output_tokens"] == 1200
            and obj["reasoning"]["effort"] == "none" and obj["truncation"] == "disabled"
            and obj["text"]["format"]["type"] == "json_schema"
            and obj["text"]["format"]["strict"] is True)
    return _final(obj)
