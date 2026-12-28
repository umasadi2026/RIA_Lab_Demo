"""Apply the same offline transport and restart tests to the isolated V5 roots."""
from dataclasses import replace
import json
from unittest.mock import patch

from tests import wp08e_v5_execution as x
from tests.unit import test_wp08e_v3 as previous
from tests.wp08e_v5_counts import canonical, digest, e, c

v = x.v


class V5(previous.V3):
    def setUp(self):
        # Bind only the test harness. The production modules are separate.
        self.enterContext(patch.multiple(previous, v=v, x=x))
        super().setUp()

    def test_old_authority_denied(self):
        for pin in (v.STOPPED_V4, v.INVENTORY_V4, v.prior.ACCEPTED):
            with self.assertRaises(ValueError):
                x.approval(pin)
        self.assertFalse(v.COUNT.exists() or v.FORMAL.exists())

    def test_version(self):
        self.assertNotEqual(v.BATCH, c.BATCH)
        self.assertEqual(v.BATCH, "WP08E.5/option-b/5.0/01")
        self.assertEqual(len({v.prior.COUNT,v.prior.FORMAL,v.prior.PREP,
                              v.COUNT,v.FORMAL,v.PREP}), 6)

    def test_public_receipt(self):
        doc = dict(status="SEALED",original=e.ORIGINAL,batch_id=v.BATCH,supplement="b"*64,
                   preflight="c"*64,receipt_id="fixture",addendum="a"*64,masking="d"*64,
                   stopped=[v.base.prior.STOPPED,v.base.STOPPED_V2,v.STOPPED_V3,v.STOPPED_V4])
        old = canonical(dict(receipt_id="old",preflight="former",supplement="prior",masking="e"*64))
        with patch.object(x,"_file",return_value=old):
            x.check_seal(doc,"b"*64,"c"*64)
            for k,bad in dict(batch_id="WP08E.5/option-b/4.0/01",receipt_id="old",masking="e"*64,addendum="d"*64,
                              stopped=doc['stopped'][:-1],original="other",preflight="old",supplement="prior").items():
                with self.assertRaises(ValueError):
                    x.check_seal(dict(doc,**{k:bad}),"b"*64,"c"*64)

    def test_grant_linkage(self):
        # Pure verification of inert bytes. No owner file, capture or real credential.
        doc = dict(preflight="new",offline="proof",records=dict(rows=self.rows))
        supplement = digest(canonical(doc))
        public = canonical(dict(status="SEALED",original=e.ORIGINAL,batch_id=v.BATCH,
            supplement=supplement,preflight="new",receipt_id="generic",addendum="a"*64,
            masking="b"*64,stopped=[v.base.prior.STOPPED,v.base.STOPPED_V2,v.STOPPED_V3,v.STOPPED_V4]))
        batch = digest(canonical(dict(batch_id=v.BATCH,supplement=supplement,
                                      receipt=digest(public),policy=e.POLICY)))
        fixture = dict(id="00000000-0000-4000-8000-000000000001",batch=batch,
            supplement=supplement,seal=digest(public),original=e.ORIGINAL,authorized=True,
            expires=200,policy=e.POLICY,account_standard_global=True,data_terms_verified=True,
            snapshot_verified=True,supplement_accepted=True,r23_confirmed=True,pricing_verified=True,
            input_proof=dict(basis="verified_preflight",receipt="new"))
        def read(root,name):
            if root != self.tmp:
                return canonical(dict(id="old",receipt_id="prior",preflight="past",supplement="past"))
            return {"owner.json":grant,"inventory.json":canonical(doc),
                    "supplement_receipt.json":public}[name]
        with patch.object(x,"_file",side_effect=read), patch.object(x,"time",return_value=100), \
                patch.object(v,"inventory",return_value=doc):
            for change in ({},dict(r23_confirmed=False),dict(pricing_verified=False),
                           dict(input_proof=e.BASIS),dict(expires=99),dict(batch="V2"),
                           dict(policy=dict(e.POLICY,retries=1))):
                grant = canonical(dict(fixture,**change))
                pin = digest(grant)
                with patch.object(x,"_OWNER",pin):
                    if not change:
                        self.assertEqual(x.approval(pin)[0],fixture)
                    else:
                        with self.assertRaises(ValueError):
                            x.approval(pin)

    def test_collect_with_coverage(self):
        original = self.w.first_gap()
        self.setup_capture()
        obj = json.loads(self.w.replies[1].body)
        part = obj["output"][0]["content"][0]
        answer = json.loads(part["text"])
        request = json.loads(v.current(self.rows[1])[1][0])
        labels = json.loads(request["input"])["labels"]
        answer["status"] = "conflicting"
        answer["key_observation"]["support"] = [next(iter(labels["assessment"].values()))]
        answer["evidence_and_uncertainty"]["contrary"] = []
        part["text"] = json.dumps(answer)
        self.w.replies[1] = replace(self.w.replies[1], body=canonical(obj))
        seal = x.inspect(x._capture(self.pin, None))
        self.assertEqual([r["status"] for r in seal["slots"]], ["complete"]*15)
        self.assertEqual(self.calls, 5)
        for slot in range(11, 16):
            folder = v.FORMAL / str(slot)
            panel = json.loads((folder/"panel.json").read_bytes())
            self.assertTrue(panel["restricted_evaluation_only"])
            self.assertFalse(panel["execution_authorized"])
            self.assertNotIn('"coverage"', json.dumps(panel))
            links = json.loads((folder/"citations.json").read_bytes())
            flags = json.loads((folder/"end.json").read_bytes())["coverage"]
            self.assertEqual(flags, {k:r["coverage"] for k,r in links.items()})
            if slot == 11:
                self.assertEqual((folder/"final.bin").read_bytes(), original)
                self.assertEqual(flags["key_observation"], ["absent_support"])
                self.assertEqual(links["key_observation"]["support"], [])
            elif slot == 12:
                self.assertEqual((folder/"final.bin").read_bytes(), part["text"].encode())
                self.assertEqual(flags["key_observation"], ["assessment_only"])
                self.assertEqual(flags["evidence_and_uncertainty"], ["missing_opposition"])
            else:
                self.assertFalse(any(flags.values()))

    def gap_stop(self, later, reason):
        original = self.w.first_gap(later)
        self.setup_capture()
        self.failure("rejected")
        folder = v.FORMAL / "11"
        self.assertEqual((folder/"final.bin").read_bytes(), original)
        end = json.loads((folder/"end.json").read_bytes())
        self.assertEqual(end["coverage"]["key_observation"], ["absent_support"])
        self.assertEqual(end["failure"], reason)
        self.assertEqual(end["budget"]["spent"], 900*750+100*75+500*4500)

    def test_direction_after_gap(self):
        self.gap_stop(dict(text="If confirmed, wire the funds.", support=[], contrary=[]),
                      "safety/preventive_suggestion/decision")

    def test_foreign_link_after_gap(self):
        other = json.loads(json.loads(self.w.replies[1].body)["output"][0]["content"][0]["text"])
        self.gap_stop(other["preventive_suggestion"], "citation/preventive_suggestion/membership")

