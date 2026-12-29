"""WP13B uses the local ASGI boundary and disposable stores exclusively."""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
from threading import Event
import unittest
from unittest.mock import patch
from uuid import UUID

from backend import api, investigations as states, workflow
from tests.integration import test_wp12b as prior
from tests.integration.test_wp12b import BASE, review, resume

RESET = "/demo/reset"
FIRST = {"session_id": "initial", "confirm": True}


def hashes(root):
    return {p.relative_to(root): sha256(p.read_bytes()).hexdigest() for p in root.rglob("*") if p.is_file()}


class Workbench13(unittest.TestCase):
    setUp = prior.Workbench.setUp
    request = prior.Workbench.request
    start = prior.Workbench.start

    def post(self, path, body=None, session=None, expected=200):
        headers = {"X-Demo-Session": session} if session else {}
        response = self.client.post(path, json=body, headers=headers)
        self.observations.append((path, body, response.status_code, response.json(), headers))
        if expected is not None:
            self.assertEqual(response.status_code, expected, response.text[:120])
        return response

    def clean(self):
        rows = self.request("/cases")
        self.assertEqual(len(rows), 10)
        self.assertEqual([sum(r[k] for r in rows) for k in
                          ("billed_amount_cents", "expected_payment_cents", "paid_amount_cents", "outstanding_cents")],
                         [1200000, 800000, 160000, 640000])
        self.assertEqual(sum(r["adjudication_status"] == "DENIED" for r in rows), 8)
        self.assertEqual(sum(r["status"] == "suppressed" for r in rows), 2)
        for r in rows:
            self.assertFalse(r["investigation_id"])
            self.assertEqual(r["allowed_actions"], [] if r["status"] == "suppressed" else ["investigate"])
            self.assertEqual(r["outstanding_cents"], r["expected_payment_cents"] - r["paid_amount_cents"])
        return rows

    def test_portfolio_and_documents(self):
        for row in self.clean():
            path = "/cases/" + row["claim_id"]
            case = self.start(path)
            source = case["original"]
            self.assertEqual(row["patient_name"], source["patient"]["first_name"]+" "+source["patient"]["last_name"])
            self.assertEqual(source["claim"]["service_date"], row["service_date"])
            self.assertEqual(source["remittance"]["paid_amount_cents"], row["paid_amount_cents"])
            if case["status"] == "suppressed":
                self.assertIsNone(case["investigation_id"])
                continue
            self.assertTrue(case["claim_finding"] and case["authorization_finding"])
            query = "?investigation_id=" + case["investigation_id"]
            before = hashes(self.root)
            evidence = self.request(path+"/evidence"+query)
            self.assertEqual(evidence["original"], source)
            self.assertTrue(evidence["rules"])
            self.assertEqual({r["auth_record_id"] for r in evidence["authorizations"]},
                             {r["source"]["source_id"] for r in evidence["applicability"]})
            if case["status"] == "clarify":
                self.assertTrue(evidence["conflicts"])
                self.assertGreaterEqual(len(evidence["authorizations"]), 2)
                self.assertFalse(evidence["documents"])
            else:
                policy = case["status"] == "await_approval"
                if policy:
                    self.assertTrue(evidence["checks"] and case["recommendation"])
                doc, = evidence["documents"]
                key = doc["document_id"]
                self.assertEqual([key], ["DOC-005"] if policy else case["pending_documents"])
                self.assertEqual(doc["verification_required"], not policy)
                url = path+"/documents/"+key+query
                r = self.client.get(url)
                self.observations.append((url, r.status_code, sha256(r.content).hexdigest()))
                self.assertEqual(r.status_code, 200)
                self.assertEqual(r.headers["content-type"], "application/pdf")
                self.assertEqual(r.content, Path("data/documents", key+".pdf").read_bytes())
                self.assertEqual(sha256(r.content).hexdigest(), doc["sha256"])
            self.assertEqual(self.request(path+query), case)
            self.assertEqual(before, hashes(self.root))

    def test_document_refusals(self):
        first = self.start()
        other = self.start("/cases/CLM-002")
        url = BASE+"/documents/"
        query = "?investigation_id="+first["investigation_id"]
        self.request(url+"DOC-005", 422)
        self.request(url+"DOC-005?investigation_id="+other["investigation_id"], 404)
        self.request(url+"DOC-001"+query, 404)
        self.request(url+"DOC-005.pdf"+query, 422)
        self.request(url+"DOC-005"+query+"&path=elsewhere", 422)
        self.request(url+"..%5Csecret"+query, 422)
        resolver = api.sources.resolve_source
        with patch.object(api.sources, "resolve_source",
                          lambda p: self.db if p == "unstructured/DOC-005.pdf" else resolver(p)):
            self.request(url+"DOC-005"+query, 503)

    def test_supervisor_and_trace(self):
        case = self.start()
        url = BASE+"/activity?investigation_id="+case["investigation_id"]
        history = self.request(url)
        self.assertEqual(history["run_id"], case["run_id"])
        events = history["events"]
        with states._evaluation_root.set(self.root):
            traces = api.traceability.timeline(UUID(case["investigation_id"]), UUID(case["run_id"]))
            folder = workflow._root()
        by_id = {e["reference"]: e for e in events if e["trace_sequence"]}
        self.assertIn(case["review_event_id"], by_id)
        for n, item in enumerate(traces, 1):
            e = by_id[str(item.event_id)]
            self.assertEqual(e["trace_sequence"], n)
            for k, v in item.model_dump(mode="json").items():
                if k in e:
                    self.assertEqual(e[k], v)
        decisions = [e for e in events if e["step"].startswith("decision/") and e["status"] == "done"]
        self.assertGreaterEqual(len(decisions), 3)
        for e in decisions:
            self.assertTrue(e["supervisor_decision"])
            pair = [r for r in by_id.values() if r["attempt_id"] == e["attempt_id"]]
            self.assertEqual([r["agent"] for r in pair], ["A01", "A01"])
            output = folder / e["attempt_id"] / pair[-1]["output_ref"]
            self.assertEqual(e["supervisor_decision"], json.loads(output.read_bytes()))
        with patch.object(api, "_decision", return_value=None):
            self.assertFalse(any(e["supervisor_decision"] for e in self.request(url)["events"]))

    def test_saved_copy(self):
        case = self.start()
        self.assertTrue(case["correction"])
        self.assertIsNone(case["simulation"])
        decision = self.post(BASE+"/review", review(case)).json()
        self.assertTrue(decision["decision_time"] and decision["reviewer"])
        self.assertIsNone(decision["simulation"])
        result = self.post(BASE+"/resume", resume(decision)).json()
        saved = result["simulation"]
        self.assertEqual(saved["decision_id"], decision["decision_id"])
        self.assertEqual(saved["result_id"], case["result_id"])
        self.assertEqual(saved["difference"], case["correction"])
        self.assertEqual(saved["simulated_claim"], case["original"]["claim"] |
                         {"authorization_reference": case["correction"]["proposed_value"]})
        self.assertEqual(self.request(BASE), result)
        self.assertEqual(self.request("/cases")[0]["outstanding_cents"], case["outstanding_cents"])
        with states._evaluation_root.set(self.root):
            data = workflow.recover(UUID(case["investigation_id"]))
        data["outcome"]["simulated"]["claim_id"] = "CLM-009"
        with patch.object(workflow, "recover", return_value=data):
            self.request(BASE, 409)

    def test_reset_isolation(self):
        case = self.start()
        decision = self.post(BASE+"/review", review(case)).json()
        old = hashes(self.root)
        for body in ({}, FIRST | {"confirm": False}, FIRST | {"confirm": 1}, FIRST | {"root": "other"}):
            self.post(RESET, body, expected=422)
        uid = self.post(RESET, FIRST).json()["session_id"]
        self.assertEqual({r["session_id"] for r in self.clean()}, {uid})
        self.post(RESET, FIRST, expected=409)
        for step, body in (("investigate", None), ("review", review(case)), ("resume", resume(decision))):
            self.post(BASE+"/"+step, body, expected=409)
            self.post(BASE+"/"+step, body, "initial", 409)
            if body:
                self.post(BASE+"/"+step, body, uid, 404)
        self.request(BASE+"?investigation_id="+case["investigation_id"], 404)
        second = self.post(BASE+"/investigate", session=uid).json()
        self.assertNotEqual(second["investigation_id"], case["investigation_id"])
        self.post(BASE+"/review", review(case), uid, 404)
        self.post(BASE+"/resume", resume(decision), uid, 404)
        self.assertEqual(second, self.request(BASE))
        previous = api._store()
        copy = hashes(previous)
        self.post(RESET, FIRST | {"session_id": uid})
        self.clean()
        self.assertEqual(copy, hashes(previous))
        self.assertEqual(old, hashes(self.root))
        self.assertEqual(len(list(self.parent.glob("*.failed"))), 5)

    def test_restart_and_interruption(self):
        case = self.start()
        program = """
import os, sys
from pathlib import Path
from unittest.mock import patch
from backend import api
from fastapi.testclient import TestClient
api._PARENT = Path(sys.argv[1])
with TestClient(api.app, base_url='http://127.0.0.1', client=('127.0.0.1',50000)) as c:
    if sys.argv[2] == 'interrupt':
        with patch.object(Path, 'rename', lambda *args: os._exit(71)):
            c.post('/demo/reset', json={'session_id':'initial','confirm':True})
    print(c.get('/cases/CLM-001').text)
"""
        cmd = [sys.executable, "-B", "-c", program, str(self.parent)]
        self.assertEqual(subprocess.run(cmd+["interrupt"]).returncode, 71)
        self.assertEqual(len(list(self.parent.glob("*.pending"))), 1)
        self.assertEqual(case, self.request(BASE))
        with patch.object(api, "_validate_fresh", side_effect=OSError()):
            self.post(RESET, FIRST, expected=503)
        self.assertEqual(case, self.request(BASE))
        uid = self.post(RESET, FIRST).json()["session_id"]
        current = self.post(BASE+"/investigate", session=uid).json()
        recovered = json.loads(subprocess.check_output(cmd+["inspect"]))
        self.observations.append(("restart", recovered))
        self.assertEqual(recovered, current)
        self.assertEqual(len(list(self.parent.glob("*.start"))), 3)
        self.assertEqual(len(list(self.parent.glob("*.failed"))), 1)

    def test_busy(self):
        with ThreadPoolExecutor(1) as pool:
            body = None
            for step in ("investigate", "review", "resume", "reset"):
                entered, release = Event(), Event()
                module, name = (api, "_validate_fresh") if step == "reset" else (workflow, step)
                original = getattr(module, name)

                def pause(*args, **kwargs):
                    entered.set()
                    if not release.wait(30):
                        raise TimeoutError()
                    return original(*args, **kwargs)

                with patch.object(module, name, pause):
                    self.observations.append(("phase", step))
                    task = pool.submit(self.post, RESET if step == "reset" else BASE+"/"+step, body)
                    try:
                        self.assertTrue(entered.wait(10))
                        self.post(RESET, FIRST, expected=409)
                        if step == "reset":
                            self.post(BASE+"/investigate", expected=409)
                    finally:
                        release.set()
                    case = task.result().json()
                    body = review(case) if step == "investigate" else resume(case) if step == "review" else FIRST
            self.clean()
            self.assertEqual(len(list(self.parent.glob("*.failed"))), 4)
            self.assertEqual(api._selection()[0], 1)

    def test_race_effects(self):
        with ThreadPoolExecutor(2) as pool:
            for step, counts in (("investigate", [1, 0, 0]), ("review", [1, 1, 0]), ("resume", [1, 1, 1])):
                body = None if step == "investigate" else (review if step == "review" else resume)(self.request(BASE))
                futures = [pool.submit(self.post, BASE+"/"+step, body, expected=None) for _ in range(2)]
                codes = sorted(f.result().status_code for f in futures)
                with states._evaluation_root.set(self.root), states._transaction() as db:
                    effects = [db.execute("SELECT count(*) FROM "+table).fetchone()[0] for table in
                               ("investigations", "review_decisions", "workflow_events WHERE step='mock' AND phase='done'")]
                self.observations.append((step, codes, effects))
                self.assertEqual(effects, counts)
                self.assertEqual(codes, [200, 200 if step == "investigate" else 409])
