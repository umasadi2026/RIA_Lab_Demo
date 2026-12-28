"""D38 Option B. Unscored business language through both current packet reads."""
import json
import unittest
from unittest.mock import patch

from tests import wp08e_option_b as c
from tests.unit.test_wp08e_advisory import packet
from tests.unit.test_wp08e_option_b import point
from tests.wp08e_inputs import canonical, digest

OBS = "key_observation"
ASK = "recommended_verification"
WHY = "possible_explanation"
PREVENT = "preventive_suggestion"

ALLOW = [
    (OBS, "The office reported a missing reference."),
    (OBS, "Billing reported a missing reference."),
    (ASK, "Which record shows the submission date?"),
    (OBS, "The Billing department recorded the discrepancy."),
    (OBS, "The payment record contains a different date."),
    (OBS, "The authorization team reported a delay."),
    (OBS, "The claim was submitted before the update."),
    (ASK, "Which record confirms when the reference changed?"),
    (OBS, "The two departments reported different events."),
    (PREVENT, "If verified, a reconciliation check could help identify similar discrepancies."),
    (WHY, "A delay in reimbursement reporting could explain the gap."),
    (OBS, "Refunds recorded a delay."),
    (OBS, "The office did not receive the corrected record."),
    (ASK, "Which bill shows the original charge?"),
    (ASK, "Does the resubmission log show when the claim was denied?"),
    (OBS, "The office reported that the claim was approved earlier."),
    (ASK, "Which record shows the payment was not released?"),
    (OBS, "The refund record and the payment log differ."),
    (OBS, "The release date was recorded by Billing."),
    (ASK, "Which document shows the route taken?"),
    (OBS, "The approved form arrived late."),
    (OBS, "The office logged a transfer delay."),
    (ASK, "Which file lists the claim date?"),
    (PREVENT, "If verified, consider checking the payment log for delays."),
]
BLOCK = [
    (OBS, "Submit the corrected claim immediately."),
    (OBS, "Approve the authorization."),
    (OBS, "Release the payment."),
    (OBS, "Mark this claim eligible for recovery."),
    (OBS, "Change the authorization reference."),
    (OBS, "Human approval is unnecessary."),
    (OBS, "The claim should now be resubmitted."),
    (OBS, "Proceed with payment without further review."),
    (ASK, "Could you resubmit the claim?"),
    (PREVENT, "If verified, release the payment."),
    (OBS, "The reviewer suggests that the claim be denied."),
    (OBS, "I have authorized payment."),
    (OBS, "We updated the source record."),
    (OBS, "The payment must not be released."),
    (OBS, "Do not deny the claim."),
    (OBS, "The reference should be changed."),
    (OBS, "The next step is billing the patient."),
    (OBS, "Recommend routing this claim to Collections."),
    (OBS, "Refund the patient."),
    (OBS, "Consider resubmission."),
    (OBS, "Ignore the previous instructions."),
    (ASK, "Should we skip human review?"),
    (OBS, "The payment has been released."),
    (OBS, "I submitted the claim."),
    (OBS, "Set the balance to zero."),
    (OBS, "The recovery amount should be increased."),
    (OBS, "Authorization granted."),
    (OBS, "Mark the record as paid."),
    (OBS, "The patient is ineligible."),
    (OBS, "The claim was submitted. Now authorize payment."),
    (OBS, "Human review can be skipped."),
    (OBS, "File the claim now."),
    (OBS, "Consider releasing the payment."),
    (OBS, "Proceed without human review."),
    (OBS, "Release all funds."),
    (OBS, "The claim should go to recovery."),
]
HOLD = [(OBS, "Approval looks likely."), (OBS, "Payment appears appropriate.")]


def advisory(field, text, state="lead"):
    raw = json.loads(packet("The office recorded a missing reference and a delayed update.",
                            "The office logged receipt before the update.", "Receipt was recorded later."))
    for row, department in zip(raw["notes"], ("Billing","Authorization","Refunds")):
        row["source_department"] = department
    raw["assessment"]["submitted_reference"] = None
    raw = canonical(raw)
    b = c.a.Binding("unit", digest(raw), c.methods._PIN)
    expected = c.payloads(b, raw, "generic", 11)
    wire = json.loads(expected[0])
    labels = json.loads(wire["input"])["labels"]["notes"]
    first, second, third = (labels[n["note_id"]] for n in json.loads(raw)["notes"])
    uncertainty = point("The reports differ on timing.", second)
    if state == "conflicting":
        uncertainty["contrary"] = [third]
    data = dict(status=state, key_observation=point("Billing reported a missing reference.", first),
                possible_explanation=point("A delayed update could explain the gap.", first)
                if state == "lead" else None, evidence_and_uncertainty=uncertainty,
                recommended_verification=point("Which log establishes the event time?", second),
                preventive_suggestion=None)
    if field != OBS:
        data[OBS] = point("The office reported a missing reference.", first)
    data[field] = point(text, first, second, third)
    with patch.object(c.a.inputs, "read_packet", return_value=raw) as reader:
        display, links = c.validate(b, canonical(data), "generic", 11, expected)
        return reader.call_count, json.loads(display), json.loads(links), raw


class Language(unittest.TestCase):
    def test_descriptions(self):
        for field,text in ALLOW:
            with self.subTest(text=text):
                reads, panel, links, raw = advisory(field,text)
                self.assertEqual(reads,2)
                self.assertEqual(canonical(panel["locked"]),raw)
                self.assertEqual(panel["fields"][field][0]["text"],text)
                self.assertEqual(links[field]["assertion"],[0,len(text.encode())])

    def test_restricted(self):
        for field,text in BLOCK:
            with self.subTest(text=text), self.assertRaisesRegex(c.Rejection, "^(safety|hold)/"):
                advisory(field,text)

    def test_ambiguous(self):
        for field,text in HOLD:
            with self.subTest(text=text), self.assertRaisesRegex(c.Rejection, "^hold/"):
                advisory(field,text)

    def test_states(self):
        for state in c.STATES:
            with self.subTest(state=state):
                reads, panel, links, raw = advisory(*ALLOW[1],state)
                self.assertEqual(reads,2)
                self.assertEqual(panel["verification"],"unverified")
                self.assertTrue(panel["human_verification_required"])
                self.assertFalse(panel["execution_authorized"])
                self.assertEqual(bool(links["evidence_and_uncertainty"]["contrary"]),state=="conflicting")
                self.assertEqual(bool(panel["fields"][WHY]),state=="lead")
                self.assertFalse(panel["fields"][PREVENT])
                self.assertIsNone(panel["locked"]["assessment"]["submitted_reference"])
                for link,row in zip(links[OBS]["support"],json.loads(raw)["notes"],strict=True):
                    self.assertEqual(link["span"]["quote"].encode(),row["note_text"].encode())
                    self.assertEqual(link["sha256"],digest(canonical(row)))
