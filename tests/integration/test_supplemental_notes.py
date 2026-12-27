"""Independent file comparisons and disposable T06 run histories. No agents."""
import json
import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

from backend import investigations as db, traceability as trace
from backend.contracts import InvestigationState
from backend.traceability import tools as audit
from backend.tools import supplemental_notes as t

FOLDER = Path("data/supplemental/wp08_v1")
PIN = "9dd1d12ee95f0ab059030a78ff514fe4d5fc56facc34443f85ab139f878e8bf6"


class Retrieval(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(patch.object(db, "_RUNTIME", self.root))
        db.initialize()
        trace.initialize()
        self.state = InvestigationState(claim_id="CLM-001", investigation_version=1,
                                        evidence_version=7, evidence_status="missing", status="pending")
        self.meta = db.create_investigation(self.state)
        self.parent = trace.Record(investigation_id=self.meta.investigation_id, run_id=self.meta.run_id,
                                   agent_id="A05", task_id=uuid4(), invocation_id=uuid4(),
                                   attempt_id=uuid4(), timestamp=datetime.now(UTC),
                                   status="running", kind="runtime")
        trace.append(self.parent)
        self.request = dict(claim_id="CLM-001", experiment_id="EXP-01", dataset_version="1.0")
        self.assignment = None
        self.binding = self.root / f"t06-{self.meta.run_id}-assignment.json"

    def setup_run(self, exp="EXP-01"):
        self.request["experiment_id"] = exp
        self.assignment = t.assign_experiment(self.parent, exp)

    def read(self, **changes):
        return t.get_supplemental_notes(dict(self.request, **changes), parent=self.parent,
                                        assignment=self.assignment)

    def events(self):
        return trace.timeline(self.meta.investigation_id, self.meta.run_id)

    def receipt(self, result):
        return json.loads((self.root / result.receipt).read_bytes())

    def rejected(self, result, reason):
        self.assertEqual(result.reason, reason)
        self.assertNotIn("notes", result.model_dump())
        self.assertEqual(self.receipt(result)["reason"], reason)

    def positive(self, exp):
        self.setup_run(exp)
        name = exp + ".json"
        manifest = (FOLDER / "manifest.json").read_bytes()
        self.assertEqual(sha256(manifest).hexdigest(), PIN)
        data = (FOLDER / name).read_bytes()
        expected = json.loads(data)
        source = json.loads(manifest)
        digest, = [r["sha256"] for r in source["files"] if r["path"] == name]
        self.assertEqual(sha256(data).hexdigest(), digest)
        before = db.get_history(self.meta.investigation_id)
        opens = []
        original = Path.open

        def observe(path, *args, **kwargs):
            if FOLDER.resolve() in path.parents:
                opens.append((path.name, args))
            return original(path, *args, **kwargs)

        with patch.object(Path, "open", observe):
            result = self.read()
        self.assertEqual(opens, [("manifest.json", ("rb",)), (name, ("rb",))])
        self.assertEqual(result.status, "retrieved")
        self.assertEqual(len(result.notes), 3)
        self.assertEqual([n.model_dump() for n in result.notes], expected)
        self.assertEqual([n.source_department for n in result.notes],
                         ["Scheduling", "Billing", "Authorization"])
        self.assertEqual((result.file_sha256, result.manifest_sha256, result.provenance),
                         (digest, PIN, source["provenance"]))
        self.assertEqual((result.dataset_id, result.baseline, result.experiment_id,
                          result.claim_id, result.dataset_version, result.source),
                         (source["dataset_id"], source["baseline"], exp, "CLM-001", "1.0", name))
        self.assertEqual(db.get_history(self.meta.investigation_id), before)
        self.check_trace(result, "ok")
        refs = self.receipt(result)["refs"]
        self.assertEqual(refs["note_ids"], [exp + f"-N{i}" for i in range(1, 4)])
        self.assertEqual(refs["file_sha256"], digest)
        logs = self.logs()
        for row in expected:
            self.assertNotIn(row["note_text"], logs)
        for i in range(1, 6):
            other = f"EXP-0{i}"
            if other != exp:
                self.assertNotIn(other, result.model_dump_json() + logs)

    def logs(self):
        return ("".join(p.read_text() for p in self.root.glob("t06*.json"))
                + "".join(e.model_dump_json() for e in self.events()))

    def check_trace(self, result, outcome):
        start, end = self.events()[-2:]
        receipt = self.receipt(result)
        self.assertEqual((start.event_id, end.event_id), (result.start_event, result.end_event))
        self.assertEqual(end.outcome, outcome)
        self.assertEqual(receipt["parent_attempt_id"], str(self.parent.attempt_id))
        self.assertEqual(receipt["end_event"], str(end.event_id))
        for e in (start, end):
            self.assertEqual(e.evidence, ())
            self.assertEqual((e.parent_invocation_id, e.parent_task_id, e.task_id, e.run_id,
                              e.invocation_id, e.attempt_id, e.tool_name),
                             (self.parent.invocation_id, self.parent.task_id, self.parent.task_id,
                              self.meta.run_id, result.invocation_id, result.attempt_id,
                              "get_supplemental_notes"))
            self.assertEqual(receipt["attempt_id"], str(e.attempt_id))

    def test_exp_01(self):
        self.positive("EXP-01")

    def test_exp_02(self):
        self.positive("EXP-02")

    def test_exp_03(self):
        self.positive("EXP-03")

    def test_exp_04(self):
        self.positive("EXP-04")

    def test_exp_05(self):
        self.positive("EXP-05")

    def test_repeat_and_restart(self):
        self.setup_run()
        first = self.read()
        db.initialize()
        trace.initialize()
        self.assignment = t.Assignment.model_validate_json(self.assignment.model_dump_json())
        self.parent = trace.Record.model_validate_json(self.parent.model_dump_json())
        self.rejected(self.read(experiment_id="EXP-02"), "scope_mismatch")
        second = self.read()
        self.assertNotEqual(first.attempt_id, second.attempt_id)
        self.assertNotEqual(first.invocation_id, second.invocation_id)
        omit = {"attempt_id", "invocation_id", "receipt", "start_event", "end_event"}
        self.assertEqual(first.model_dump(exclude=omit), second.model_dump(exclude=omit))
        self.assertEqual(len(second.notes), 3)

    def test_selectors(self):
        self.setup_run()
        with patch.object(t, "_retrieve") as reader:
            for change, reason in [(dict(claim_id="CLM-002"), "claim_mismatch"),
                                   (dict(dataset_version="2.0"), "version_mismatch"),
                                   (dict(experiment_id="EXP-06"), "unknown_experiment")]:
                self.rejected(self.read(**change), reason)
                self.check_trace_from_last()
            for bad in (None, 1, True, 1.0, ["EXP-01"], {}, b"EXP-01"):
                for field in self.request:
                    self.rejected(self.read(**{field: bad}), "invalid_request")
            for name in ("path", "filename", "sha256", "note_text", "schema_version"):
                self.rejected(self.read(**{name: "SECRET_INPUT"}), "invalid_request")
            for value in ("*", "../EXP-01", "C:/EXP-01", r"\\host\share", "exp-01", " EXP-01"):
                self.rejected(self.read(experiment_id=value), "unknown_experiment")
            del self.request["experiment_id"]
            self.rejected(self.read(), "selection_required")
            reader.assert_not_called()
        self.assertNotIn("SECRET_INPUT", self.logs())

    def check_trace_from_last(self):
        self.assertEqual(self.events()[-1].outcome, "invalid_input")

    def test_missing_assignment(self):
        self.rejected(self.read(), "scope_mismatch")
        self.assertFalse(self.binding.exists())
        with self.assertRaises(audit.ScopeError):
            self.setup_run()

    def test_conflicting_setup(self):
        def assign(exp):
            try:
                return t.assign_experiment(self.parent, exp)
            except FileExistsError:
                return None
        with ThreadPoolExecutor(2) as pool:
            winners = list(filter(None, pool.map(assign, ("EXP-01", "EXP-02"))))
        self.assertEqual(len(winners), 1)
        self.assignment, = winners
        self.assertEqual(self.read(experiment_id=self.assignment.experiment_id).status, "retrieved")

    def test_replaced_assignment(self):
        self.setup_run()
        self.assertEqual(self.read().status, "retrieved")
        saved = self.binding.read_bytes()
        for content in (b"{", saved.replace(b"EXP-01", b"EXP-02"), saved + b" "):
            self.binding.write_bytes(content)
            self.rejected(self.read(), "scope_mismatch")
        self.binding.unlink()
        self.rejected(self.read(), "scope_mismatch")

    def test_stale_assignment(self):
        self.setup_run()
        db.save_state(self.meta.investigation_id,
                      self.state.model_copy(update={"investigation_version": 2}), expected_version=1)
        self.rejected(self.read(), "scope_mismatch")

    def test_invalid_parent(self):
        self.setup_run()
        for key in ("run_id", "investigation_id", "task_id", "invocation_id", "attempt_id"):
            result = t.get_supplemental_notes(self.request, assignment=self.assignment,
                                              parent=self.parent.model_copy(update={key: uuid4()}))
            self.rejected(result, "scope_mismatch")
            self.assertNotIn("investigation_id", self.receipt(result))
        self.assertEqual(self.events(), (self.parent,))

    def test_closed_parent(self):
        self.setup_run()
        trace.append(self.parent.model_copy(update=dict(event_id=uuid4(), status="succeeded",
                                                       duration_ms=1, timestamp=datetime.now(UTC))))
        self.rejected(self.read(), "scope_mismatch")

    def copies(self):
        self.setup_run()
        self.enterContext(patch.object(t, "_ROOT", self.root))
        folder = self.root / FOLDER
        folder.mkdir(parents=True)
        for name in ("manifest.json", "EXP-01.json"):
            (folder / name).write_bytes((FOLDER / name).read_bytes())
        return folder / "manifest.json", folder / "EXP-01.json"

    def test_manifest_first(self):
        manifest, source = self.copies()
        source.write_bytes(b"[]")
        forged = json.loads(manifest.read_bytes())
        forged["files"][0]["sha256"] = sha256(b"[]").hexdigest()
        source.unlink()
        for raw in (json.dumps(forged).encode(), b"{", manifest.read_bytes() + b" "):
            manifest.write_bytes(raw)
            result = self.read()
            self.rejected(result, "manifest_integrity")
            self.check_trace(result, "technical_failure")
            self.assertNotIn("source", self.receipt(result)["refs"])

    def test_changed_or_missing_file(self):
        _, source = self.copies()
        self.assertEqual(self.read().status, "retrieved")
        source.write_bytes(source.read_bytes().replace(b"\n", b"\r\n"))
        self.rejected(self.read(), "file_integrity")
        source.unlink()
        self.rejected(self.read(), "source_unavailable")

    def test_hardlink(self):
        _, source = self.copies()
        os.link(source, self.root / "alias")
        self.rejected(self.read(), "unsafe_source")

    def test_redirect(self):
        _, source = self.copies()
        folder = source.parent
        target = folder.rename(self.root / "elsewhere")
        if os.name == "nt":
            import _winapi
            _winapi.CreateJunction(str(target), str(folder))
        else:
            folder.symlink_to(target, target_is_directory=True)
        self.rejected(self.read(), "unsafe_source")

    def test_bad_descriptor(self):
        _, source = self.copies()
        original = Path.open
        other = self.root / "elsewhere"
        other.write_bytes(source.read_bytes())
        with patch.object(Path, "open", lambda path, *a, **kw:
                          original(other if path == source else path, *a, **kw)):
            self.rejected(self.read(), "unsafe_source")

    def test_trace_failure(self):
        self.setup_run()
        with patch.object(audit, "append", side_effect=trace.TraceFailure), self.assertRaises(trace.TraceFailure):
            self.read()
        terminal, = self.root.glob("*-end.json")
        self.assertEqual(json.loads(terminal.read_bytes())["reason"], "audit_failure")
        self.assertEqual(self.events(), (self.parent,))

    def test_failed_terminal_trace(self):
        self.setup_run()
        with patch.object(audit, "_finish", side_effect=trace.TraceFailure), self.assertRaises(trace.TraceFailure):
            self.read()
        self.rejected(self.read(), "scope_mismatch")

    def test_receipt_failure(self):
        self.setup_run()
        original = Path.open
        for suffix in ("-start.json", "-end.json"):
            def fail(path, *args, **kwargs):
                if path.name.endswith(suffix):
                    raise PermissionError
                return original(path, *args, **kwargs)
            with patch.object(Path, "open", fail), self.assertRaises(trace.TraceFailure):
                self.read()
        with self.assertRaises(trace.TraceFailure):
            self.read()

    def test_lost_start_receipt(self):
        self.setup_run()
        original = t._retrieve

        def interrupt(*args):
            result = original(*args)
            start, = self.root.glob("t06-*-start.json")
            start.unlink()
            return result

        with patch.object(t, "_retrieve", interrupt), self.assertRaises(trace.TraceFailure):
            self.read()

    def test_prior_assignment_conflict(self):
        self.setup_run()
        first = self.read()
        prior = self.receipt(first)
        prior["refs"]["experiment_id"] = "EXP-03"
        (self.root / first.receipt).write_text(json.dumps(prior))
        with self.assertRaises(trace.TraceFailure):
            self.read()

    def test_assignment_during_read(self):
        self.setup_run()
        original = t._retrieve

        def interrupt(*args):
            result = original(*args)
            self.binding.write_bytes(b"{}")
            return result

        with patch.object(t, "_retrieve", interrupt):
            self.rejected(self.read(), "scope_mismatch")

    def test_t05_preserved(self):
        from tests.integration.test_case_evidence import CaseReads
        from backend.tools.evidence_package import assemble_evidence_package
        self.setup_run()
        with self.subTest("separate authoritative store"):
            fixture = CaseReads()
            try:
                fixture.setUp()
                fixture.seed()
                result = assemble_evidence_package(fixture.request, parent=fixture.parent)
                self.assertEqual(result.status, "complete")
                prior = result.package.model_dump_json()
                with patch.object(db, "_RUNTIME", self.root):
                    self.assertEqual(self.read().status, "retrieved")
                self.assertEqual(result.package.model_dump_json(), prior)
                self.assertNotIn("EXP-01", prior)
            finally:
                fixture.doCleanups()

    def test_file_mutation_during_read(self):
        _, source = self.copies()
        original = t._checked
        seen = 0

        def change(path):
            nonlocal seen
            if path == source:
                seen += 1
                if seen == 2:
                    source.write_bytes(b"[]")
            return original(path)

        with patch.object(t, "_checked", change):
            self.rejected(self.read(), "unsafe_source")

    def test_overlapping_child(self):
        self.setup_run()
        trace.append(trace.Record(investigation_id=self.meta.investigation_id, run_id=self.meta.run_id,
                                  agent_id="A05", task_id=self.parent.task_id, invocation_id=uuid4(),
                                  parent_invocation_id=self.parent.invocation_id,
                                  attempt_id=uuid4(), timestamp=datetime.now(UTC),
                                  status="running", kind="tool", tool_name="get_claim"))
        self.rejected(self.read(), "scope_mismatch")

    def test_denied_file(self):
        _, source = self.copies()
        original = Path.open

        def deny(path, *args, **kwargs):
            if path == source:
                raise PermissionError
            return original(path, *args, **kwargs)

        with patch.object(Path, "open", deny):
            self.rejected(self.read(), "source_unavailable")

    def test_untrusted_request(self):
        self.setup_run()
        for request in (None, [], '{"experiment_id":"EXP-01","experiment_id":"EXP-02"}',
                        dict(self.request, assignment=self.assignment)):
            result = t.get_supplemental_notes(request, parent=self.parent, assignment=self.assignment)
            self.rejected(result, "invalid_request")
            self.check_trace(result, "invalid_input")

    def test_receipt_collision(self):
        self.setup_run()
        attempt = uuid4()
        target = self.root / f"t06-{attempt}-start.json"
        target.write_text("preserve")
        with patch.object(audit, "uuid4", return_value=attempt), self.assertRaises(trace.TraceFailure):
            self.read()
        self.assertEqual(target.read_text(), "preserve")
        self.assertEqual(self.events(), (self.parent,))
