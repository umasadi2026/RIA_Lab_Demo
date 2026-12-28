"""Generic, unscored component fragments only. Never render approved variations."""
import ast
import inspect
import json
import unittest
from dataclasses import FrozenInstanceError, asdict, replace
from hashlib import sha256
from unittest.mock import patch

from tests import wp08e_methods as methods


def packet(*fragments, scope="unit"):
    notes = []
    for i, text in enumerate((*fragments, "Pending.", "Pending.", "Pending.")[:3]):
        notes.append(dict(claim_id="alias", experiment_id=scope, note_id=f"{scope}-{3-i}",
                          source_department=("Desk", "Office", "Records")[i],
                          recorded_date=("2024-06-09", "2024-06-07", "2024-06-07")[i],
                          synthetic=True, version="1.0", note_text=text))
    return json.dumps(dict(assessment={"claim_id": "alias"}, notes=notes),
                      ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


def pin(raw):
    return sha256(raw).hexdigest()


def enhanced(*texts):
    raw = packet(*texts)
    return methods._render("B", raw, "unit", pin(raw))


class Methods(unittest.TestCase):
    def test_template(self):
        raw = packet("Later  wording.", "As of June 1.", "État — unchanged.")
        fields = methods._render("A", raw, "unit", pin(raw)).fields
        self.assertEqual([x.sources[0].note_id for x in fields.key_observation],
                         ["unit-1", "unit-2", "unit-3"])
        for item, n in zip(fields.key_observation, reversed(json.loads(raw)["notes"])):
            self.assertEqual(item.text.split("\n", 1)[1], n["note_text"])
            self.assertIn(n["source_department"], item.text)
            self.assertIn("recorded " + n["recorded_date"], item.text)
        self.assertEqual(fields.recommended_verification.text, "Where was the authorization reference last verified?")
        self.assertIsNone(fields.possible_explanation)

    def test_input_parity_and_repeatability(self):
        raw = packet("Message sent.", "A reference was blank.")
        with patch.object(methods.prepared, "read_packet", return_value=raw) as read:
            a, b, again, repeat = [methods.present(m, "unit") for m in "ABAB"]
        self.assertEqual(read.call_count, 8)
        self.assertEqual(a, again)
        self.assertEqual(b, repeat)
        self.assertEqual(a.assessment, b.assessment)
        self.assertEqual(a.input_sha256, b.input_sha256)
        self.assertEqual(a.input_sha256, pin(raw))
        for view in (a, b):
            self.assertTrue(view.requires_human_verification and view.synthetic)
            self.assertFalse(view.execution_authorized)
            self.assertEqual(set(asdict(view.fields)), {"key_observation", "possible_explanation",
                             "evidence_and_uncertainty", "recommended_verification", "preventive_suggestion"})
            self.assertIsNone(view.fields.possible_explanation)
            self.assertIsNone(view.fields.preventive_suggestion)
            with self.assertRaises(FrozenInstanceError):
                view.execution_authorized = True

    def test_guard_rechecks_before_return(self):
        with patch.object(methods.prepared, "read_packet", side_effect=[packet(), packet("Changed.")]):
            with self.assertRaises(ValueError):
                methods.present("A", "unit")
        with patch.object(methods.prepared, "read_packet", side_effect=ValueError):
            with self.assertRaises(ValueError):
                methods.present("B", "unit")

    def test_dates(self):
        later = enhanced("Outage on 2024-06-08.", "Field blank.")
        self.assertIn("later", later.rules)
        self.assertIn("recorded 2024-06-09", later.fields.key_observation[-1].text)
        self.assertIn("2024-06-08", later.fields.key_observation[-1].text)
        self.assertEqual(len(later.fields.recommended_verification.sources), 2)
        overlap = enhanced("Incident between May 1, 2024 and May 4, 2024.", "Field blank on May 4, 2024.")
        self.assertIn("overlap", overlap.rules)
        self.assertNotIn("later", overlap.rules)

    def test_ambiguous_time(self):
        for text in ("Outage reported on 2024-06-09.", "Incident on 2024-02-31.",
                     "Incident between 2024-06-09 and 2024-06-08.", "Outage."):
            with self.subTest(text=text):
                self.assertFalse({"overlap", "later"} & set(enhanced(text, "Reference missing.").rules))
        result = enhanced("Incident on June 8.", "Reference missing.")
        self.assertIn("year_unknown", result.rules)
        self.assertNotIn("later", result.rules)

    def test_delivery_and_application(self):
        result = enhanced("Message transmitted. Delivery acknowledged.", "Posting incomplete.")
        self.assertTrue({"transmission", "ack", "handoff"} <= set(result.rules))
        self.assertNotIn("applied", result.rules)
        self.assertIn("applied", enhanced("Update applied.").rules)

    def test_conflicting_accounts(self):
        result = enhanced("Delivery acknowledged.", "Office did not receive the update.")
        self.assertIn("accounts", result.rules)
        question = result.fields.recommended_verification
        self.assertEqual({c.department for c in question.sources}, {"Desk", "Office"})
        self.assertNotIn("accounts", enhanced("Message sent. No message received.").rules)

    def test_manual_change(self):
        result = enhanced("Reported clearing a data field.", "Reference not populated.")
        self.assertTrue({"edit", "blank"} <= set(result.rules))
        self.assertIn("before and after", result.fields.recommended_verification.text)

    def test_unknown(self):
        result = enhanced("No transaction history.", "Record unavailable.")
        self.assertIn("gap", result.rules)
        self.assertIn("archived", result.fields.recommended_verification.text)
        self.assertIsNone(enhanced().fields.recommended_verification)

    def test_receipt_is_not_a_blank_field(self):
        result = enhanced("No reference was received.")
        self.assertIn("receipt_check", result.rules)
        self.assertNotIn("blank", result.rules)
        self.assertNotIn("gap", result.rules)

    def test_report_window_is_not_incident_window(self):
        result = enhanced("Incident reported between June 8 and June 9.", "Field empty.")
        self.assertFalse({"overlap", "later", "year_unknown"} & set(result.rules))
        self.assertIn("incident_check", result.rules)

    def test_negation(self):
        for text in ("No outage occurred.", "Update not delivered.", "No transmission error.",
                     "Possibly edited the field.", "The reference was not missing.",
                     "Application to the record is unknown.", "No field was cleared."):
            with self.subTest(text=text):
                view = enhanced(text)
                self.assertEqual(view.rules, ("qualification", "abstain"))
                self.assertIsNone(view.fields.recommended_verification)

    def test_missing_reference_polarity(self):
        for wording in ("was not", "wasn't", "wasn’t", "was"):
            text = f"The reference {wording} missing."
            with self.subTest(text=text):
                view = enhanced(text)
                fields = view.fields
                question = fields.recommended_verification
                if wording == "was":
                    evidence, = fields.evidence_and_uncertainty
                    self.assertEqual(view.rules, ("blank", "field_check"))
                    observation, = fields.key_observation
                    self.assertIn("Missing reference reported", observation.text)
                    self.assertIsNotNone(question)
                    self.assertEqual(question.text, "Which saved field value can be compared with the outbound record?")
                    cited = (observation, evidence, question)
                else:
                    self.assertEqual(view.rules, ("qualification", "abstain"))
                    self.assertEqual(fields.key_observation, ())
                    self.assertIsNone(question)
                    qualification, abstention = fields.evidence_and_uncertainty
                    self.assertEqual(len(abstention.sources), 3)
                    self.assertIn(qualification.sources[0], abstention.sources)
                    cited = (qualification,)
                for item in cited:
                    ref, = item.sources
                    self.assertEqual((ref.quote, ref.start, ref.end), (text, 0, len(text.encode("utf-8"))))

    def test_exact_byte_spans(self):
        raw = packet("Café.  Message sent. Message sent.", "Field missing.")
        notes = {n["note_id"]: n for n in json.loads(raw)["notes"]}
        for method in ("A", "B"):
            fields = methods._render(method, raw, "unit", pin(raw)).fields
            for item in (*fields.key_observation, *fields.evidence_and_uncertainty,
                         fields.recommended_verification):
                self.assertTrue(item.sources)
                for ref in item.sources:
                    n = notes[ref.note_id]
                    self.assertEqual(n["note_text"].encode()[ref.start:ref.end], ref.quote.encode())
                    self.assertEqual((ref.department, ref.recorded_date), (n["source_department"], n["recorded_date"]))
        starts = [x.sources[0].start for x in fields.key_observation if "sent" in x.sources[0].quote]
        self.assertEqual(starts, [len("Café.  ".encode()), len("Café.  Message sent. ".encode())])

    def test_bad_citations(self):
        raw = packet("Message sent.")
        view = enhanced("Message sent.")
        item, = view.fields.key_observation
        ref, = item.sources
        for change in (dict(note_id="foreign"), dict(version="changed"), dict(quote="changed"),
                       dict(start=-1), dict(end=200), dict(department="foreign"), dict(recorded_date="altered")):
            altered = replace(item, sources=(replace(ref, **change),))
            bad = replace(view, fields=replace(view.fields, key_observation=(altered,)))
            with self.assertRaises(ValueError):
                methods.verify(bad, raw, "unit", pin(raw))

    def test_bad_input(self):
        raw = packet()
        for change in (dict(note_id="other-1"), dict(experiment_id="other"), dict(claim_id="wrong"),
                       dict(synthetic=False), dict(note_id="unit-2"), dict(recorded_date="unknown")):
            altered = json.loads(raw)
            altered["notes"][0].update(change)
            data = json.dumps(altered, sort_keys=True, separators=(",", ":")).encode()
            with self.assertRaises(ValueError):
                methods._render("A", data, "unit", pin(data))
        with self.assertRaises(ValueError):
            methods._render("B", raw, "unit", pin(packet("Other.")))

    def test_generic_scope(self):
        alternate = packet("Message sent.", scope="different")
        result = methods._render("B", alternate, "different", pin(alternate))
        self.assertEqual(result.rules, enhanced("Message sent.").rules)
        self.assertNotIn("unit-", str(result))
        tree = ast.parse(inspect.getsource(methods))
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                self.assertNotRegex(node.value, r"(?:EXP-|CLM-|AUTH-)\d|20\d\d-\d\d-\d\d")
