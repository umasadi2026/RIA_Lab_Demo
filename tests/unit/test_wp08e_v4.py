"""Apply the same offline transport and restart tests to the isolated V4 roots."""
from unittest.mock import patch

from tests import wp08e_v4_execution as x
from tests.unit import test_wp08e_v3 as previous
from tests.wp08e_v4_counts import canonical, digest, e, c

v = x.v


class V4(previous.V3):
    def setUp(self):
        # Bind only the test harness. The production modules are separate.
        self.enterContext(patch.multiple(previous, v=v, x=x))
        super().setUp()

    def test_old_authority_denied(self):
        for pin in (v.STOPPED_V3, v.INVENTORY_V3, v.prior.ACCEPTED):
            with self.assertRaises(ValueError):
                x.approval(pin)
        self.assertFalse(v.COUNT.exists() or v.FORMAL.exists())

    def test_version(self):
        self.assertEqual(c.BATCH, "WP08E.5/option-b/4.0/01")
        self.assertEqual(len({v.prior.COUNT,v.prior.FORMAL,v.prior.PREP,
                              v.COUNT,v.FORMAL,v.PREP}), 6)

    def test_public_receipt(self):
        doc = dict(status="SEALED",original=e.ORIGINAL,batch_id=c.BATCH,supplement="b"*64,
                   preflight="c"*64,receipt_id="fixture",addendum="a"*64,masking="d"*64,
                   stopped=[v.base.prior.STOPPED,v.base.STOPPED_V2,v.STOPPED_V3])
        old = canonical(dict(receipt_id="old",preflight="former",supplement="prior",masking="e"*64))
        with patch.object(x,"_file",return_value=old):
            x.check_seal(doc,"b"*64,"c"*64)
            for k,bad in dict(batch_id="WP08E.5/option-b/3.0/01",receipt_id="old",masking="e"*64,addendum="d"*64,
                              stopped=doc['stopped'][:-1],original="other",preflight="old",supplement="prior").items():
                with self.assertRaises(ValueError):
                    x.check_seal(dict(doc,**{k:bad}),"b"*64,"c"*64)

    def test_grant_linkage(self):
        # Pure verification of inert bytes. No owner file, capture or real credential.
        doc = dict(preflight="new",offline="proof",records=dict(rows=self.rows))
        supplement = digest(canonical(doc))
        public = canonical(dict(status="SEALED",original=e.ORIGINAL,batch_id=c.BATCH,
            supplement=supplement,preflight="new",receipt_id="generic",addendum="a"*64,
            masking="b"*64,stopped=[v.base.prior.STOPPED,v.base.STOPPED_V2,v.STOPPED_V3]))
        batch = digest(canonical(dict(batch_id=c.BATCH,supplement=supplement,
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
