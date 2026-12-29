"""WP12B. Exercise the public HTTP boundary with isolated synthetic stores only."""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from http.client import HTTPConnection
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from uuid import UUID, uuid4

from fastapi.testclient import TestClient

from backend import api, investigations as states, orchestration as ops, workflow

BASE = "/cases/CLM-001"
URL = "http://127.0.0.1"


def binding(case):
    return {k: case[k] for k in ("investigation_id", "investigation_version", "evidence_version")}


def review(case, choice="approve"):
    return dict(**binding(case), request_id=case["request_id"], target=case["target"],
                recommendation_version=case["recommendation_version"], decision=choice,
                reason="Scripted analyst control", evidence_reviewed=True)


def resume(case):
    return dict(**binding(case), decision_id=case["decision_id"])


class Workbench(unittest.TestCase):
    def setUp(self):
        self.parent = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(api, "_PARENT", self.parent))
        self.root = api._store(True)
        self.db = self.root / "investigations.db"
        self.client = self.enterContext(TestClient(api.app, base_url=URL, client=("127.0.0.1", 50000)))
        self.observations = []

    def request(self, path, status=200, body=None):
        response = self.client.get(path) if body is None else self.client.post(path, json=body)
        self.assertEqual(response.status_code, status, response.text[:200])
        data = response.json()
        self.observations.append((path, body, status, data))
        if status != 200:
            self.assertEqual(set(data), {"code", "message"})
            for value in ("internal-secret", "Traceback", str(self.root), "OSError"):
                self.assertNotIn(value, response.text)
        return data

    def start(self, base=BASE, status=200):
        response = self.client.post(base+"/investigate")
        self.assertEqual(response.status_code, status, response.text[:200])
        self.observations.append((base+"/investigate", None, status, response.json()))
        return response.json()

    def test_routes_and_candidates(self):
        spec = self.request("/openapi.json")
        self.assertEqual({(p, tuple(v)) for p, v in spec["paths"].items()}, {
            ("/cases/{id}/documents/{document_id}", ("get",)), ("/demo/reset", ("post",)),
            ("/cases", ("get",)), ("/cases/{id}", ("get",)),
            *(("/cases/{id}/"+p, ("get",)) for p in ("activity", "evidence")),
            *(("/cases/{id}/"+p, ("post",)) for p in ("investigate", "review", "resume"))})
        cases = self.request("/cases")
        self.assertEqual(len(cases), 10)
        self.assertTrue(all(c["investigation_id"] is None for c in cases))
        self.assertEqual(self.request(BASE)["status"], "not_started")
        for n in (9,10):
            self.assertEqual(self.start(f"/cases/CLM-{n:03}")["status"], "suppressed")
        self.assertEqual(self.request("/cases"), cases)

    def test_validation(self):
        self.request("/cases/CLM-999",404)
        self.start("/cases/CLM-999",404)
        self.request("/cases/invalid",422)
        self.request(BASE+"/review",422,{"reviewer_role":"internal-secret"})
        self.request(BASE+"/investigate",422,{"database":"internal-secret"})
        self.request(BASE+"/activity",422)
        self.request(BASE+"/evidence?investigation_id="+str(uuid4()),404)
        self.request(BASE+"/resume",422,{})
        self.request("/cases?path=internal-secret",422)
        self.assertEqual(self.client.post(BASE+"/investigate",headers={"origin":"http://other"}).status_code,403)
        self.assertEqual(self.client.get("/cases",headers={"host":"other"}).status_code,403)

    def test_reads_and_evidence(self):
        case = self.start()
        self.assertEqual(case["status"], "await_approval")
        self.assertTrue(case["target"])
        self.assertEqual(case["correction"]["proposed_value"], "AUTH-4601")
        before = sha256(self.db.read_bytes()).digest()
        query = "?investigation_id="+case["investigation_id"]
        self.assertEqual(case, self.request(BASE+query))
        self.assertEqual(self.request("/cases")[0]["investigation_id"], case["investigation_id"])
        history = self.request(BASE+"/activity"+query)
        self.assertTrue(history["historical"])
        events = history["events"]
        self.assertEqual([e["timestamp"] for e in events], sorted(e["timestamp"] for e in events))
        self.assertEqual({e["agent"] for e in events if e["agent"]},{"A01","A02","A03","A05"})
        refs = self.request(BASE+"/evidence"+query)["references"]
        self.assertTrue(any(e["source_id"]=="DOC-005" and e["page_number"]==1 and e["excerpt"] for e in refs))
        self.assertTrue(any(e["kind"]=="rule" for e in refs))
        self.assertEqual(before, sha256(self.db.read_bytes()).digest())

    def test_approval(self):
        case = self.start()
        record = self.request(BASE+"/review",body=review(case))
        self.assertEqual(record["status"], "decision_recorded")
        self.assertEqual(self.request(BASE), record)
        self.request(BASE+"/review",409,review(case))
        self.assertEqual(self.request(BASE+"/resume",body=resume(record))["status"], "simulated_only")
        self.request(BASE+"/resume",409,resume(record))
        self.assertEqual(self.request(BASE)["status"], "simulated_only")

    def test_rejection(self):
        record = self.request(BASE+"/review",body=review(self.start(),"reject"))
        self.assertEqual(self.request(BASE+"/resume",body=resume(record))["status"], "rejected")
        self.request(BASE+"/resume",409,resume(record))
        self.assertIsNone(self.request(BASE)["correction"])

    def test_holds(self):
        for n in (2,5,6,7,8):
            path = f"/cases/CLM-{n:03}"
            case = self.start(path)
            self.assertEqual(case["status"], "clarify" if n==8 else "verify_document")
            data = self.request(path+"/evidence?investigation_id="+case["investigation_id"])
            self.assertTrue(data["conflicts"] if n==8 else data["pending_documents"])
            self.request(path+"/review",409,review(case))
            choice = "clarify" if n==8 else "request_evidence"
            record = self.request(path+"/review",body=review(case, choice))
            self.assertEqual(self.request(path+"/resume",body=resume(record))["status"], "clarification_held")

    def test_cross_case(self):
        case = self.start()
        other = "/cases/CLM-003"
        second = self.start(other)
        for suffix in ("", "/activity", "/evidence"):
            self.request(other+suffix+"?investigation_id="+case["investigation_id"],404)
        self.request(other+"/review",404,review(case))
        self.request(other+"/review",409,review(second)|{"target":case["target"]})
        record = self.request(BASE+"/review",body=review(case))
        self.request(other+"/resume",404,resume(record))
        self.assertEqual(self.request(other), second)

    def test_stale_and_unauthorized(self):
        case = self.start()
        self.request(BASE+"/resume",422,binding(case))
        self.request(BASE+"/resume",409,binding(case)|{"decision_id":str(uuid4())})
        for field in ("reviewer_role","database","reviewer_id"):
            self.request(BASE+"/review",422,review(case)|{field:"internal-secret"})
        for field, value in (("request_id",str(uuid4())),("recommendation_version",9),
                             ("investigation_version",99),("evidence_version",99),("evidence_reviewed",False)):
            self.request(BASE+"/review",409,review(case)|{field:value})
        record = self.request(BASE+"/review",body=review(case))
        self.request(BASE+"/resume",409,resume(record)|{"decision_id":str(uuid4())})
        self.request(BASE+"/resume",409,resume(record)|{"evidence_version":9})
        with states._evaluation_root.set(self.root):
            iid = UUID(record["investigation_id"])
            s = states.get_state(iid)
            states.save_state(iid,s.model_copy(update=dict(investigation_version=s.investigation_version+1,
                              evidence_version=s.evidence_version+1)),expected_version=s.investigation_version)
        self.request(BASE+"/resume",409,resume(record))
        self.assertEqual(self.request(BASE)["status"], "held")

    def test_duplicates(self):
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(lambda _:self.start(),range(2)))
            self.assertCountEqual([r["status"] for r in results],["await_approval","inspection_only"])
            self.assertEqual(len({r["investigation_id"] for r in results}),1)
            case = self.request(BASE)
            self.assertEqual(self.start()["status"],"inspection_only")
            for path, body in [("/review",review(case)),("/resume",None)]:
                if body is None:
                    body = resume(self.request(BASE))
                replies = list(pool.map(lambda _:self.client.post(BASE+path,json=body),range(2)))
                self.observations.extend((path,body,r.status_code,r.json()) for r in replies)
                self.assertCountEqual([r.status_code for r in replies],[200,409])
        with states._evaluation_root.set(self.root), states._transaction() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM workflow_events WHERE step='mock' AND phase='done'").fetchone()[0],1)

    def test_interrupted(self):
        with patch.object(ops.a02_runtime,"run_a02",side_effect=OSError("internal-secret")):
            self.assertEqual(self.start(status=503)["code"],"unavailable")
        case = self.request(BASE)
        self.assertEqual(case["status"],"held")
        query = "?investigation_id="+case["investigation_id"]
        self.request(BASE+"/evidence"+query,409)
        self.assertTrue(any(e["status"]=="failed" for e in self.request(BASE+"/activity"+query)["events"]))
        self.assertEqual(self.start()["status"],"inspection_only")

    def test_unfinished(self):
        with states._evaluation_root.set(self.root):
            meta = ops.intake("CLM-004")
            with self.assertRaises(KeyboardInterrupt), ops.operation(meta.investigation_id,1,"A02"):
                raise KeyboardInterrupt()
        path="/cases/CLM-004"
        self.assertEqual(self.request(path)["status"],"held")
        history = self.request(path+"/activity?investigation_id="+str(meta.investigation_id))
        self.assertEqual(history["unfinished_steps"], ["A02"])
        self.assertEqual(self.start(path)["status"],"inspection_only")
        self.request(path+"/evidence?investigation_id="+str(meta.investigation_id),409)

    def test_timeout(self):
        with patch.object(workflow,"investigate",side_effect=TimeoutError("internal-secret")):
            self.assertEqual(self.start(status=504)["code"],"timeout")

    def test_missing_evidence_receipt(self):
        path = "/cases/CLM-004"
        case = self.start(path)
        self.assertEqual(case["status"], "await_approval")
        receipt = next(self.root.glob("*/output.sha256"))
        receipt.rename(receipt.with_suffix(".withheld"))
        self.request(path+"/evidence?investigation_id="+case["investigation_id"],409)
        self.request(path+"/review",409,review(case))
        self.assertIsNone(self.request(path)["correction"])

    def test_store_isolation(self):
        with patch.object(api,"_PARENT",None), patch.object(states,"_transaction",side_effect=AssertionError):
            self.assertEqual(self.request("/cases",503)["code"],"storage")
            self.assertEqual(self.start(status=503)["code"],"storage")
        with self.assertRaises(FileExistsError):
            api._store(True)
        marker = self.root/"wp12-schema.sha256"
        marker.write_text("wrong")
        self.request("/cases",503)
        self.start(status=503)
        self.assertIsNone(states._evaluation_root.get())

    def test_no_database_fallback(self):
        self.db.rename(self.root/"withheld.db")
        with patch.object(states,"_RUNTIME",self.parent):
            for path in ("/cases", BASE, BASE+"/activity", BASE+"/evidence"):
                self.assertEqual(self.request(path,503)["code"], "storage")
            for suffix in ("review", "resume"):
                self.request(BASE+"/"+suffix,503,{})
            self.start(status=503)
        self.assertFalse(self.db.exists())
        self.assertFalse((self.parent/"investigations.db").exists())

    def test_restart_and_swagger(self):
        case = self.start()
        record = self.request(BASE+"/review",body=review(case))
        # A different interpreter and a real loopback Uvicorn listener. No reload or external connection.
        script = """
import socket,sys,uvicorn
from pathlib import Path
from backend import api
api._PARENT=Path(sys.argv[1])
with socket.socket() as sock:
    sock.bind(('127.0.0.1',0))
    class Local(uvicorn.Server):
        async def startup(self,*a,**kw):
            await super().startup(*a,**kw)
            print(sock.getsockname()[1],flush=True)
    Local(uvicorn.Config(api.app,log_level='error',access_log=False,proxy_headers=False)).run(sockets=[sock])
"""
        with subprocess.Popen([sys.executable,"-B","-c",script,str(self.parent)],stdout=subprocess.PIPE) as proc:
            try:
                port=int(proc.stdout.readline())
                for path in ("/docs","/openapi.json","/static-offline-docs/swagger-ui-bundle.js",
                             "/static-offline-docs/swagger-ui.css",BASE,BASE+"/resume"):
                    client=HTTPConnection("127.0.0.1",port,timeout=15)
                    try:
                        if path.endswith("/resume"):
                            client.request("POST",path,json.dumps(resume(record)),{"Content-Type":"application/json"})
                        else:
                            client.request("GET",path)
                        reply=client.getresponse()
                        raw=reply.read()
                        self.assertEqual(reply.status,200)
                        self.observations.append((path,reply.status,len(raw),sha256(raw).hexdigest()))
                        if path=="/docs":
                            self.assertIn(b"/static-offline-docs/swagger-ui-bundle.js",raw)
                            self.assertNotIn(b"cdn.jsdelivr",raw)
                        elif path==BASE:
                            self.assertEqual(json.loads(raw),record)
                        elif path.endswith("/resume"):
                            self.assertEqual(json.loads(raw)["status"],"simulated_only")
                    finally:
                        client.close()
            finally:
                proc.terminate()
        self.request(BASE+"/resume",409,resume(record))
