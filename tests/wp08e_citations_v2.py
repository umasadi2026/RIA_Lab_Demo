"""D38 Method C V2.0. Offline request construction only. Keep the sealed reader unchanged."""
from typing import Literal

from pydantic import TypeAdapter

from tests import wp08e_advisory as advisory, wp08e_preparation as original
from tests.wp08e_inputs import canonical, digest

VERSION = "2.0"
PROMPT = advisory.PROMPT + """
For source assessment, key is the exact field name in the assessment object. Never put the field value in key. Use the value only as supported content. Set quote to null and role to support.
For source note, key is the original note ID. Use unique verbatim complete sentences from that note for quote, including punctuation."""


class AssessmentCitation(advisory.Source):
    source: Literal["assessment"]
    key: Literal[*sorted(advisory._BASE)]
    quote: None
    role: Literal["support"]


class NoteCitation(advisory.Source):
    source: Literal["note"]
    quote: advisory.Text


CITATION = TypeAdapter(AssessmentCitation | NoteCitation)


def _schema():
    # Narrow only the generation schema. Exact packet resolution still belongs to _validate.
    schema = advisory.Advisory.model_json_schema()
    citation = CITATION.json_schema()
    branches = citation.pop("$defs")
    for branch in branches.values():
        for prop in branch["properties"].values():
            if "const" in prop:
                prop["enum"] = [prop.pop("const")]
    schema["$defs"].update(branches)
    schema["$defs"]["Source"] = citation
    return canonical(schema)


SCHEMA = _schema()
SPEC = digest(PROMPT.encode() + SCHEMA)


def request(packet):
    body = original._decode(original.request(packet))
    body["instructions"] = PROMPT
    body["text"]["format"]["schema"] = original._decode(SCHEMA)
    return canonical(body)
