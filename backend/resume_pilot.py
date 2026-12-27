"""Single-case owner recovery. No live grant in WP07E.2B.2."""
import os
import sys
from hashlib import sha256
from uuid import UUID

from backend import investigations as states, pilot, traceability
from backend.agents import a03_runtime, a04_runtime, a04_openai as api

# Pin the entire accepted handover, including the exact case, run and invocation IDs.
_DATABASE = "4FFF7A8D57088F99F3EA77BA1833199FDDC5A48B39F7C7829B5708118F50384D"
_ORIGINAL = "7234E6B52AB0DB3509521C2073FA408FCD5CFC1300B8D4D91D28A9F45A3C5859"
REPORT = "WP07_E2_Recovery_V1.0.md"
PACKET = "WP07_E2_RecoveryPacket_V1.0.json"
_OWNER_GRANT = False


def _pin(path, expected):
    if (path.is_symlink() or not path.is_file() or path.stat().st_nlink != 1
            or sha256(path.read_bytes()).hexdigest().upper() != expected):
        raise ValueError("Handover artifact changed")


def _folder():
    root = states._RUNTIME
    folder = root / "reports"
    if (root != pilot.ROOT / "runtime" or root.is_symlink() or root.is_junction()
            or folder.is_symlink() or folder.is_junction() or not folder.is_dir()):
        raise ValueError("Unexpected retained store")
    if any((folder / name).exists() or (folder / name).is_symlink()
           for name in (REPORT, PACKET, pilot.PACKET)):
        raise ValueError("Conflicting pilot artifacts")
    return folder


def _lineage(events, state, prior, failed):
    starts = {}
    terminals = []
    for event in events:
        if event.kind not in ("agent", "tool") or event.run_id != failed.run_id:
            raise ValueError("Unexpected activity")
        if event.status == "running":
            if event.attempt_id in starts:
                raise ValueError("Duplicate attempt")
            starts[event.attempt_id] = event
        else:
            first = starts.pop(event.attempt_id, None)
            if not first or any(getattr(first, field) != getattr(event, field) for field in (
                    "agent_id", "task_id", "invocation_id", "parent_invocation_id", "kind", "tool_name")):
                raise ValueError("Unpaired trace")
            terminals.append(event)
    if (starts or len(terminals) != 19 or any(e.status != "succeeded" for e in terminals[:-1])
            or [e.agent_id for e in terminals if e.kind == "agent"] != ["A02", "A03", "A04"]):
        raise ValueError("Missing or unexpected trace history")
    a02, a03, a04 = (e for e in terminals if e.kind == "agent")
    result = failed.result
    if (a02.parent_invocation_id or a03.parent_invocation_id != a02.invocation_id
            or prior.parent_invocation_id != a02.invocation_id or prior.invocation_id != a03.invocation_id
            or a03.output_ref != str(failed.upstream_id) or prior.task_id != a03.task_id
            or state.task_ids != (a02.task_id, a03.task_id)
            or a04 != terminals[-1] or a04.status != "failed" or a04.error_code != "execution_failed"
            or a04.parent_invocation_id != prior.invocation_id or result.parent_invocation_id != prior.invocation_id
            or a04.input_ref != a03.output_ref or a04.output_ref != str(result.result_id)
            or a04.invocation_id != result.invocation_id or a04.task_id != result.task_id):
        raise ValueError("Unrelated execution lineage")


def _eligible():
    """Read-only check. No initialization or fallback to another database."""
    pilot._check_policy()
    root = states._RUNTIME
    database = root / "investigations.db"
    if any(root.glob("investigations.db-*")):
        raise ValueError("Database not quiescent")
    _pin(root / "reports" / pilot.REPORT, _ORIGINAL)
    _pin(database, _DATABASE)
    with states._transaction() as db:
        if (db.execute("PRAGMA quick_check").fetchall() != [("ok",)]
                or db.execute("PRAGMA foreign_key_check").fetchone()
                or db.execute("SELECT 1 FROM sqlite_schema WHERE name='openai_pilot'").fetchone()
                or db.execute("SELECT 1 FROM a04_attempts").fetchone()):
            raise ValueError("Ambiguous store or prior provider activity")
        (row,) = db.execute("SELECT investigation_id FROM investigations WHERE claim_id='CLM-002'")
        key = UUID(row[0])
        # The pilot initializes document review, but not necessarily general review.
        general = db.execute("SELECT 1 FROM sqlite_schema WHERE name='review_requests'").fetchone()
        if (db.execute("SELECT 1 FROM document_requests WHERE investigation_id=?", row).fetchone()
                or general and db.execute("SELECT 1 FROM review_requests WHERE investigation_id=?", row).fetchone()):
            raise ValueError("Review already exists")
        (detail,) = db.execute("""SELECT invocation_id,result_id,version,payload FROM a04_results
                                  WHERE investigation_id=?""", row)
        failed = a04_runtime.Execution.model_validate_json(detail[3])
    meta, state = a04_runtime._active(key, 3)
    result = failed.result
    if (meta.current_version != 3 or state.evidence_version != 3 or state.claim_id != "CLM-002"
            or failed.run_id != meta.run_id or failed.saved_version is not None or failed.attempts
            or detail[:3] != (str(result.invocation_id), str(result.result_id), None)
            or result.investigation_id != key or result.task.investigation_version != 3
            or result.task.claim_id != state.claim_id or result.status != "failed"
            or result.error_code != "missing_credentials" or result.grounding != "not_checked"
            or result.interpretations):
        raise ValueError("Expected original pre-dispatch failure")
    prior, docs = a04_runtime._upstream(key, 3, result.parent_invocation_id, failed.upstream_id)
    if (prior.pending_documents != ("DOC-001",) or result.task.documents != docs
            or tuple(s.document_id for s in failed.sources) != ("DOC-001",)
            or failed.sources[0].extraction != "complete"):
        raise ValueError("Changed document scope")
    _lineage(traceability.timeline(key, meta.run_id), state, prior, failed)
    _pin(database, _DATABASE)
    return key, a03_runtime.Execution(meta.run_id, prior, 3, failed.upstream_id)


def main(args):
    if args != ["--resume-live"] or not _OWNER_GRANT:
        print("Live resume disabled. Separate owner authorization required.")
        return 2
    try:
        folder = _folder()
        _eligible()
        if api._LIVE_APPROVED or not sys.stdin.isatty():
            raise ValueError("Interactive owner session required")
        print("Owner only. Confirm separate approval, unchanged standard global GPT-6.1 Terra terms, "
              "no previous dispatch, free count and unused USD 0.25 ceiling. USD/M input 1, cached "
              "0.05, 30m write 1.25, output 5. One count, one interpretation maximum, 12000/4000, no retries.")
        if input("Type RESUME CLM-002 DOC-001 to confirm: ") != "RESUME CLM-002 DOC-001":
            return 2
        if problem := api.credential_error(os.environ.get("OPENAI_API_KEY")):
            print(problem)
            return 2
        _folder()

        armed = False

        def existing_case():
            nonlocal armed
            # Only the winner of exclusive report creation reaches this check.
            context = _eligible()
            armed = True
            api._LIVE_APPROVED = True
            return context

        try:
            code = pilot._record(api.OpenAIPilot(), folder, existing_case, REPORT, PACKET)
        finally:
            if armed:
                api._LIVE_APPROVED = False
        print("Report", REPORT, pilot.STOP)
        return code
    except (Exception, KeyboardInterrupt):
        print("Resume blocked or interrupted.", pilot.STOP)
        return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
