"""Owner-operated WP07E.2. Importing or running without --live never dispatches."""
import json
import os
import re
import sys
from datetime import UTC, datetime
from decimal import Decimal
from hashlib import sha256
from pathlib import Path

from backend import document_reviews, investigations as states, traceability
from backend.agents import a02_runtime, a03_runtime, a04_runtime, a04_openai as api
from backend.contracts import InvestigationState
from backend.tools import sources

ROOT = Path(__file__).resolve().parents[1]
REPORT = "WP07_E2_LivePilot_V1.0.md"
PACKET = "WP07_E2_ReviewPacket_V1.0.json"
STOP = "STOP. Do not repeat the command. Retain the database and reports for reconciliation."


def _integrity():
    manifest = (ROOT / "docs/TEST_RESULTS.md").read_text(encoding="utf-8")
    pins = re.findall(r"(?m)^\| ([\w.-]+) \| `([A-F0-9]{64})` \|$", manifest)
    if len(pins) != 9 or len(sources._FILES) != 9:
        raise ValueError("Manifest unavailable")
    for logical in sources._FILES:
        path = sources.resolve_source(logical)
        if (path.name, sha256(path.read_bytes()).hexdigest().upper()) not in pins:
            raise ValueError("Frozen source changed")


def _check_policy():
    _integrity()
    if (api.MODEL != "gpt-6.1-terra" or api.POLICY != api.Policy("OpenAI", "gpt-6.1-terra",
            "WP07E.2 CLM-002 DOC-001 initial interpretation", 12000, 4000, 1, 0, 1000, 1250, 50, 5000)
            or api.RESERVE != 35_000_000 or api.CEILING != 250_000_000
            or api.OpenAIPilot.limits != api.Limits(calls=1, retries=0, context_chars=32000,
                                                    request_bytes=65536, response_bytes=32768)
            or api.MAX_BODY != 262144 or api.TIMEOUT != 60):
        raise ValueError("Policy drift")


def _preflight():
    _check_policy()
    with states._transaction() as db:  # read-only mode will not create a replacement
        if db.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
            raise states.StorageError("Integrity check failed")
        if db.execute("SELECT 1 FROM sqlite_schema WHERE name='openai_pilot'").fetchone():
            if db.execute("SELECT 1 FROM openai_pilot WHERE pilot='E2-live'").fetchone():
                raise ValueError("Pilot already consumed")
        if db.execute("SELECT 1 FROM investigations WHERE claim_id='CLM-002'").fetchone():
            raise states.InvestigationConflict("CLM-002 already exists")
    folder = states._RUNTIME / "reports"
    if not folder.is_dir() or folder.is_symlink() or folder.is_junction():
        raise ValueError("Report folder unavailable")
    if any((folder / name).exists() or (folder / name).is_symlink() for name in (REPORT, PACKET)):
        raise ValueError("Prior pilot artifacts exist")
    return folder


def _context():
    traceability.initialize()
    a03_runtime.initialize()
    a04_runtime.initialize()
    state = InvestigationState(claim_id="CLM-002", investigation_version=1, evidence_version=1,
                               status="pending", evidence_status="missing")
    key = states.create_investigation(state).investigation_id
    first = a02_runtime.run_a02(key, expected_version=1)
    if first.saved_version != 2 or first.result.business_outcome != "authorization_investigation_warranted":
        raise ValueError("A02 ineligible")
    prior = a03_runtime.run_a03(key, claim_id="CLM-002", expected_version=2, upstream=first.result)
    if (prior.saved_version != 3 or prior.result.suggested_next_step != "A04"
            or prior.result.pending_documents != ("DOC-001",)):
        raise ValueError("Unexpected correspondence")
    return key, prior


def _reconcile(adapter, report):
    if not adapter.attempts:
        print("No completed adapter attempt. Check reservation and traces before drawing billing conclusions.",
              file=report)
        return
    attempt, = adapter.attempts
    record = attempt.provider_record
    print(f"Mode {record['mode']} · request {attempt.request.request_id} · attempt {attempt.attempt_id}",
          file=report)
    for path in (api.COUNT, api.CREATE):
        entry = next((x for x in record["exchanges"] if x["path"] == path), None)
        if not entry:
            print(f"- {path} not dispatched", file=report)
            continue
        print(f"- {path} attempted once · {entry['client_request_id']} · HTTP "
              f"{entry.get('http_status', 'unknown')}", file=report)
        try:
            data = json.loads(entry["response"])
            if path == api.COUNT:
                count = data.get("input_tokens")
                if type(count) is int:
                    print(f"- Preflight input count {count}", file=report)
            elif attempt.usage:
                usage = data["usage"]
                details = usage["input_tokens_details"]
                print(f"- Input {attempt.usage.input_tokens}, cache reads {details['cached_tokens']}, "
                      f"writes {details['cache_write_tokens']}. Output {attempt.usage.output_tokens} "
                      f"includes {usage['output_tokens_details']['reasoning_tokens']} reasoning.", file=report)
        except (KeyError, ValueError, AttributeError, RecursionError):
            print("- Response details unavailable", file=report)
    cost = record["calculated_nanos"]
    estimate = "unresolved" if cost is None else f"USD {Decimal(cost) / 10**9:.9f}"
    print(f"Calculated usage cost {estimate}. Reservation USD 0.035. Unreserved ceiling USD 0.215. "
          "No remaining count or interpretation permission. Actual billing and final balance unresolved.",
          file=report)
    if cost is not None:
        print(f"Estimated unused ceiling USD {Decimal(api.CEILING - cost) / 10**9:.9f}. "
              "Local controls cannot guarantee provider billing.", file=report)


def _execute(adapter, folder):
    return _record(adapter, folder, _context, REPORT, PACKET)


def _record(adapter, folder, context, report_name, packet_name):
    with (folder / report_name).open("x", encoding="utf-8") as report:
        print("# WP07E.2 · Owner pilot", datetime.now(UTC).isoformat(), file=report)
        print("OpenAI gpt-6.1-terra · CLM-002 / DOC-001 · standard global · USD 0.25 ceiling. "
              "Human verification pending. A03 revalidation not run. No recovery action. "
              "See WP07E.2 preparation report for controls and tests. D22 applies. R18 remains open.",
              file=report, flush=True)
        try:
            key, prior = context()
            print(f"Investigation {key} · A03 result {prior.result_id} · version 3", file=report, flush=True)
            _integrity()
            print("Nine source hashes matched. Initial A02 and A03 completed. "
                  "Only DOC-001 pending. Prompt a04-1.0. One count, one interpretation maximum, "
                  "12000 input / 4000 output including reasoning. Zero retries.", file=report, flush=True)
            run = a04_runtime.run_a04(key, expected_version=3, a03_invocation_id=prior.result.invocation_id,
                                      a03_result_id=prior.result_id, simulation=adapter)
            result = run.result
            print(f"Interpretation workflow {result.status} · {result.error_code or result.outcome} · "
                  f"deterministic grounding {result.grounding} · evidence {result.verification_status} · "
                  f"saved version {run.saved_version} · invocation {result.invocation_id}", file=report)
            _integrity()
            if not run.saved_version:
                print("No reviewable execution.", result.error_code or result.outcome)
                return 1
            ref = dict(version=run.saved_version, invocation_id=result.invocation_id)
            stored = a04_runtime.get_execution(key, **ref)
            review = a04_runtime.request_review(key, **ref)
            _, prepared = document_reviews.inspect_request(review.request.request_id)
            packet = dict(original_pdf="data/documents/DOC-001.pdf",
                          pages=[vars(p) for p in prepared.context()[0].pages],
                          review=review.model_dump(mode="json"), execution=stored.model_dump(mode="json"),
                          instructions="Inspect the complete original PDF for accuracy, omissions, dates, "
                                       "restrictions, cancellations and contradictions. No decision recorded.")
            with (folder / packet_name).open("x", encoding="utf-8") as output:
                json.dump(packet, output, ensure_ascii=False, indent=2)
            print(f"Review request {review.request.request_id} · evidence version "
                  f"{review.request.evidence_version} · runtime/reports/{packet_name}", file=report)
            print(result.outcome, result.grounding, result.verification_status, "| review packet", packet_name)
            return 0 if result.outcome == "candidate" and result.grounding == "supported" else 1
        except Exception:
            print("Execution interrupted. Check stored attempts before inferring interpretation, "
                  "grounding or billing status.", file=report)
            raise
        finally:
            _reconcile(adapter, report)
            print(STOP, file=report)


def main(args):
    if args != ["--live"]:
        print("Offline. No pilot requested.")
        return 2
    try:
        if states._RUNTIME != ROOT / "runtime" or api._LIVE_APPROVED:
            raise ValueError("Unexpected runtime")
        _preflight()
        print("Owner only. Confirm current OpenAI global standard gpt-6.1-terra Structured Outputs access, "
              "free count and USD/M rates 1 input, 0.05 cached, 1.25 default 30m write, 5 output. "
              "No premiums. Confirm the original retained store and unused USD 0.25 ceiling. "
              "One count and at most one interpretation, 12000/4000 tokens, no retries.")
        if input("If all terms match, type RUN CLM-002 DOC-001 (never enter a key here): ") != "RUN CLM-002 DOC-001":
            print("Cancelled offline.")
            return 2
        if problem := api.credential_error(os.environ.get("OPENAI_API_KEY")):
            print(problem)
            return 2
        folder = _preflight()
        api._LIVE_APPROVED = True
        try:
            code = _execute(api.OpenAIPilot(), folder)
        finally:
            api._LIVE_APPROVED = False
        print("Report", REPORT, "|", STOP)
        return code
    except states.InvestigationConflict:
        print("Existing CLM-002 investigation.", STOP)
    except (Exception, KeyboardInterrupt):
        print("Pilot blocked or interrupted. Check retained artifacts.", STOP)
    return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
