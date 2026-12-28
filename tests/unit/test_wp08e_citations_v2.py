"""Unscored synthetic checks for the offline Method C citation contract."""
import json
import unittest
from dataclasses import replace
from unittest.mock import patch

from tests import wp08e_advisory as a, wp08e_citations_v2 as v2
from tests import wp08e_preflight as counts
from tests.unit.test_wp08e_advisory import harness, sample, statement, TEXT
from tests.wp08e_inputs import canonical, digest


class CitationContract(unittest.TestCase):
    def setUp(self):
        packets, plan = harness()
        self.packet = json.loads(packets["unit"])
        self.binding = plan[0]
        self.fact = dict(source="assessment", key="claim_id", quote=None, role="support")
        self.note = sample()["key_observation"]["citations"][0]

    def validate(self, ref, value="alias"):
        data = sample()
        if ref["source"] == "assessment":
            data["key_observation"] = statement("fact", value, ref)
        else:
            data["key_observation"]["citations"] = [ref]
        raw = canonical(self.packet)
        binding = replace(self.binding, packet_sha256=digest(raw))
        with patch.object(a.inputs, "read_packet", return_value=raw) as read:
            result = a.validate(binding, canonical(data))
            self.assertEqual(read.call_count, 2)
            return result

    def test_wire_shape(self):
        old, new = json.loads(a.SCHEMA), json.loads(v2.SCHEMA)
        defs = new["$defs"]
        self.assertEqual(defs["Source"], {"anyOf": [
            {"$ref": "#/$defs/AssessmentCitation"}, {"$ref": "#/$defs/NoteCitation"}]})
        assessment, note = defs.pop("AssessmentCitation"), defs.pop("NoteCitation")
        for branch, source in ((assessment, "assessment"), (note, "note")):
            self.assertFalse(branch["additionalProperties"])
            self.assertEqual(set(branch["required"]), {"key", "quote", "source", "role"})
            self.assertEqual(set(branch["properties"]), set(branch["required"]))
            self.assertEqual(branch["properties"]["source"]["enum"], [source])
        props = assessment["properties"]
        self.assertEqual(props["key"]["enum"], sorted(a._BASE))
        self.assertEqual(len(props["key"]["enum"]), 6)
        self.assertEqual(props["role"]["enum"], ["support"])
        self.assertEqual(props["quote"]["type"], "null")
        prior = old["$defs"]["Source"]["properties"]
        for key in ("key", "role"):
            self.assertEqual(note["properties"][key], prior[key])
        quote = note["properties"]["quote"].copy()
        quote.pop("title", None)
        self.assertIn(quote, prior["quote"]["anyOf"])
        defs["Source"] = old["$defs"]["Source"]
        self.assertEqual(old, new)

    def test_request_changes_only_instructions_and_schema(self):
        raw = canonical(self.packet)
        old = json.loads(v2.original.request(raw))
        new = json.loads(v2.request(raw))
        self.assertTrue(v2.PROMPT.startswith(a.PROMPT))
        for phrase in ("field name", "field value", "original note ID", "verbatim complete sentences"):
            self.assertIn(phrase, v2.PROMPT)
        self.assertNotIn(TEXT, v2.PROMPT)
        self.assertNotIn("alias", v2.PROMPT)
        old["instructions"] = v2.PROMPT
        old["text"]["format"]["schema"] = json.loads(v2.SCHEMA)
        self.assertEqual(new, old)
        self.assertNotEqual(v2.SPEC, v2.original.SPEC)
        with self.assertRaises(ValueError):
            counts.payload(raw, digest(v2.request(raw)))

    def test_each_name_non_null(self):
        for key in sorted(a._BASE):
            with self.subTest(key=key):
                self.packet["assessment"][key] = "alias"
                ref = dict(self.fact, key=key)
                self.assertEqual(v2.CITATION.validate_python(ref).model_dump(), ref)
                review = self.validate(ref)
                self.assertEqual(review.evidence[0].locator, "assessment." + key)
                self.assertTrue(review.human_verification_required)
                self.assertFalse(review.execution_authorized)

    def test_original_shape_allows_value_but_resolution_and_successor_reject(self):
        for key in ("alias", "unknown", "unit-3", "Claim_id", "claim_id "):
            ref = dict(self.fact, key=key)
            with self.subTest(key=key):
                a.Source.model_validate(ref)
                with self.assertRaises(ValueError):
                    v2.CITATION.validate_python(ref)
                with self.assertRaises(ValueError):
                    self.validate(ref)

    def test_null_absent_or_changed_fact(self):
        ref = dict(self.fact, key="service_date")
        v2.CITATION.validate_python(ref)
        with self.assertRaises(ValueError):
            self.validate(ref)
        self.packet["assessment"]["service_date"] = None
        with self.assertRaises(ValueError):
            self.validate(ref, "null")
        self.packet["assessment"]["service_date"] = "pending"
        with self.assertRaises(ValueError):
            self.validate(ref, "different")

    def test_branch_constraints(self):
        for ref in (dict(self.fact, quote=TEXT), dict(self.fact, role="contrary"),
                    dict(self.note, quote=None), dict(self.note, role="invented"),
                    dict(self.note, extra=True), dict(self.fact, source="note")):
            with self.subTest(ref=ref):
                with self.assertRaises(ValueError):
                    v2.CITATION.validate_python(ref)
                with self.assertRaises(ValueError):
                    self.validate(ref)

    def test_note_lookup_and_quotation_still_required(self):
        for ref in (dict(self.note, key="claim_id"), dict(self.note, key="foreign-3"),
                    dict(self.note, quote="Entry"), dict(self.note, quote="Altered.")):
            with self.subTest(ref=ref):
                v2.CITATION.validate_python(ref)
                with self.assertRaises(ValueError):
                    self.validate(ref)

    def test_note_span_and_roles(self):
        for role in ("support", "contrary"):
            ref = dict(self.note, role=role)
            self.assertEqual(v2.CITATION.validate_python(ref).model_dump(), ref)
        span = self.validate(self.note).evidence[0].span
        self.assertEqual(self.packet["notes"][0]["note_text"].encode()[span.start:span.end], TEXT.encode())
