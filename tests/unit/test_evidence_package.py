"""Local T05 invariants. No agent or store required."""
import unittest
from types import SimpleNamespace
from uuid import uuid4

from pydantic import ValidationError

from backend.tools import evidence_package as t
from backend.tools.rules import Exposure


class PackageContract(unittest.TestCase):
    def test_no_complete_without_evidence(self):
        with self.assertRaises(ValidationError):
            t.AssemblyResult(status="complete",reason="verified",attempt_id=uuid4())

    def test_no_approval_override(self):
        with self.assertRaises(ValidationError):
            t.PolicyEvidence(rules=(),validation_status="not_evaluated",
                             reason="Incomplete",human_approval_required=False)

    def test_exact_zero_and_large_integer(self):
        for expected,paid,total in ((0,0,0),(100,101,0),(2**60,1,2**60-1)):
            case = SimpleNamespace(currency="USD",expected_payment_cents=expected,
                                   paid_amount_cents=paid,potential_exposure_cents=total,
                                   calculation_event_id=uuid4())
            self.assertEqual(t._financial(case,None,Exposure("ok",total)).reconciled_cents,total)

    def test_untrusted_financial_inputs(self):
        for bad in (True,None,-1,"5",1.5):
            with self.subTest(bad=bad),self.assertRaises(ValidationError):
                t.FinancialEvidence(currency="USD",billed_cents=None,expected_payment_cents=bad,
                    paid_amount_cents=0,saved_exposure_cents=1,calculation_event_id=uuid4(),
                    calculation_status="invalid_input",recalculated_cents=None,reconciled_cents=None)
