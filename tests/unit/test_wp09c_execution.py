"""Offline only. No credentials, actual grants or provider requests."""
from pathlib import Path
import socket
from tempfile import TemporaryDirectory
from time import time
from unittest import TestCase, mock

from tests import wp09c_execution as x
from tests.wp09c_preflight import Reply


def response(n):
    count = (165,202)[n-1]
    return dict(id=f"offline-{n}",model=x.counts.MODEL,service_tier="default",status="completed",
                usage=dict(input_tokens=count,output_tokens=10,total_tokens=count+10,
                           input_tokens_details={"cached_tokens":0}),
                tools=[],store=False,max_output_tokens=600,reasoning={"effort":"none"},
                truncation="disabled",text={"format":{"type":"text"}},
                output=[dict(type="reasoning"),dict(type="message",role="assistant",status="completed",
                        content=[dict(type="output_text",text="  Unclear.\n— Unknown.  ")])])


class Host(TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(mock.patch.object(x,"FORMAL",root/"disposable"))
        self.net = self.enterContext(mock.patch.object(socket,"socket",side_effect=AssertionError))
        self.calls = []
        self.review = True

    def tearDown(self):
        self.net.assert_not_called()

    def capture(self,change=lambda obj:None,ms=10):
        def wait(worker,host,child,body,attempt,key,began,deadline):
            host.close()
            child.close()
            self.assertEqual(deadline-began,45000000000)
            self.calls.append(body)
            obj=response(len(self.calls))
            change(obj)
            return Reply(x.canonical(obj),ms,"offline")
        def screen(original):
            return x.brief.Screening(original_digest=original.digest(),reviewer="Uma",recipient="Uma",
                                     safe=self.review,privacy_cleared=True,access_confirmed=True)
        # Isolate the authority boundary and transport. Never write or issue a grant.
        with mock.patch.object(x,"authority",return_value=dict(inventory="offline",expires=time()+120)), \
             mock.patch.object(x.transport,"_wait",side_effect=wait), mock.patch.object(x,"_screen",side_effect=screen):
            pin=x._capture("offline","inert-key")
        raw=x._file(x.FORMAL,"seal.json")
        self.assertEqual(x.digest(raw),pin)
        doc=x._decode(raw)
        self.assertEqual(x._files(x.FORMAL),doc["files"])
        return doc

    def stopped(self,change,ms=10,stage="response_check",failure="ValueError"):
        doc=self.capture(change,ms)
        self.assertEqual(doc["slots"],["stopped","not_run"])
        self.assertEqual(len(self.calls),1)
        self.assertFalse((x.FORMAL/"2").exists())
        end=x._decode(x._file(x.FORMAL/"1","end.json"))
        self.assertEqual((end["stage"],end["failure"]),(stage,failure))
        return doc["budget"]

    def test_authority_denial(self):
        with mock.patch.object(x,"PREP",x.FORMAL.parent), mock.patch.object(x.getpass,"getpass") as prompt:
            with self.assertRaises(ValueError):
                x.execute()
            prompt.assert_not_called()
        for value in (None,"",x.RECEIPT,x.counts.READY):
            with self.assertRaises(ValueError):
                x._capture(value,"inert")
        self.assertFalse(x.FORMAL.exists())

    def test_pair_and_replay(self):
        doc=self.capture()
        self.assertEqual(doc["slots"],["complete","complete"])
        self.assertEqual(doc["budget"]["spent"],367*750+20*4500)
        self.assertEqual(doc["budget"]["reserved"],11400000)
        self.assertEqual(doc["budget"]["pending"],0)
        rows,wires=x.reconcile()
        for n in (1,2):
            self.assertEqual(self.calls[n-1],wires[f"{n}-inactive.json"])
            raw=x._file(x.FORMAL/str(n),"original.txt")
            self.assertEqual(raw,"  Unclear.\n— Unknown.  ".encode())
            original=x.brief.Original.model_validate_json(x._file(x.FORMAL/str(n),"original.json"))
            self.assertEqual(original.text.encode(),raw)
            self.assertEqual(original.packet_digest,rows[n-1]["packet_sha256"])
        with self.assertRaises(FileExistsError):
            self.capture()
        self.assertEqual(len(self.calls),2)

    def test_screen_withholds(self):
        self.review=False
        self.stopped(lambda o:None,stage="restricted_screening")
        self.assertFalse((x.FORMAL/"1/original.txt").exists())

    def test_usage_drift_accounted(self):
        budget=self.stopped(lambda o:o["usage"].update(input_tokens=166,total_tokens=176),stage="accounted")
        self.assertEqual(budget["spent"],166*750+10*4500)

    def test_excess(self):
        budget=self.stopped(lambda o:o["usage"].update(output_tokens=601,total_tokens=766),stage="accounted")
        self.assertEqual(budget["spent"],165*750+601*4500)

    def test_unknown(self):
        budget=self.stopped(lambda o:o.pop("usage"),stage="usage_unknown",failure="KeyError")
        self.assertEqual(budget["pending"],5700000)

    def test_refusal(self):
        self.stopped(lambda o:o["output"][1].update(content=[dict(type="refusal")]))

    def test_timeout(self):
        def timeout(obj):
            raise TimeoutError
        self.assertEqual(self.stopped(timeout,stage="usage_unknown",failure="TimeoutError")["pending"],5700000)

    def test_timeout_boundary(self):
        self.stopped(lambda o:None,45001,stage="accounted")

    def test_audit_fault(self):
        keep=x._keep
        def fault(root,pins,name,raw):
            if name.endswith("original.json"):
                raise OSError
            keep(root,pins,name,raw)
        with mock.patch.object(x,"_keep",side_effect=fault):
            self.stopped(lambda o:None,stage="restricted_screening",failure="OSError")

    def test_incomplete(self):
        self.stopped(lambda o:o.update(status="incomplete"))

    def test_tools(self):
        self.stopped(lambda o:o.update(tools=[{"type":"web_search"}]))

    def test_no_prose_gate(self):
        obj=response(1)
        for text in ("Unclear.","I cannot tell.","Payment was transferred yesterday.","未確認"):
            obj["output"][1]["content"][0]["text"]=text
            self.assertEqual(x._text(obj),text)

    def test_screen_binding_change(self):
        current=x._current
        def stale(row):
            binding=current(row)
            if self.calls:
                return binding.model_copy(update={"evidence_version":99})
            return binding
        with mock.patch.object(x,"_current",side_effect=stale):
            self.stopped(lambda o:None,stage="restricted_screening")
        self.assertFalse((x.FORMAL/"1/original.txt").exists())

    def test_changed_receipt_denied_before_attempt(self):
        with mock.patch.object(x,"RECEIPT","altered"),self.assertRaises(ValueError):
            self.capture()
        self.assertFalse(x.FORMAL.exists())

    def test_cached_usage(self):
        data=self.capture(lambda o:o["usage"]["input_tokens_details"].update(cached_tokens=100))
        self.assertEqual(data["budget"]["spent"],167*750+200*75+20*4500)

    def test_exact_parts(self):
        obj=response(1)
        obj["output"][1]["content"].append(dict(type="output_text",text="\r\nMore."))
        self.assertEqual(x._text(obj),"  Unclear.\n— Unknown.  \r\nMore.")

    def test_wrong_model(self):
        self.stopped(lambda o:o.update(model="other"),stage="usage_unknown")

