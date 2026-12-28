"""D38 local, unscored deterministic components. No dispatch or assessment writes."""
import re
from dataclasses import dataclass, field
from calendar import monthrange
from datetime import date
from pathlib import Path
from typing import Literal

from backend.tools.supplemental_notes import _decode
from tests import wp08e_inputs as prepared

_PIN = "6c84ffbebd6202534c52b05512d6bef497bcec6e177fbffc02697c6648eb4cf2"
_ROOT = Path(__file__).resolve().parents[1] / "runtime/wp08_e1_v1/inputs"


@dataclass(frozen=True)
class _Note:
    claim_id: str
    experiment_id: str
    note_id: str
    version: str
    source_department: str
    recorded_date: str
    note_text: str
    synthetic: bool


@dataclass(frozen=True)
class Citation:
    note_id: str
    version: str
    department: str
    recorded_date: str
    start: int
    end: int
    quote: str


@dataclass(frozen=True)
class Item:
    text: str
    sources: tuple[Citation, ...]


@dataclass(frozen=True)
class Fields:
    key_observation: tuple[Item, ...]
    evidence_and_uncertainty: tuple[Item, ...]
    recommended_verification: Item | None
    possible_explanation: None = field(default=None, init=False)
    preventive_suggestion: None = field(default=None, init=False)


@dataclass(frozen=True)
class View:
    method: Literal["A", "B"]
    experiment_id: str
    input_sha256: str
    assessment: bytes
    fields: Fields
    rules: tuple[str, ...]
    requires_human_verification: Literal[True] = field(default=True, init=False)
    execution_authorized: Literal[False] = field(default=False, init=False)
    synthetic: Literal[True] = field(default=True, init=False)


def _cite(note, start=0, end=None):
    """Half-open UTF-8 byte offsets within the original decoded note_text."""
    text = note.note_text
    quote = text[start:end]
    offset = len(text[:start].encode())
    return Citation(note.note_id, note.version, note.source_department, note.recorded_date,
                    offset, offset + len(quote.encode()), quote)


def _packet(raw, exp, expected_hash):
    prepared.require(type(raw) is bytes and prepared.digest(raw) == expected_hash)
    packet = _decode(raw)
    prepared.require(prepared.canonical(packet) == raw and set(packet) == {"assessment", "notes"})
    rows = [_Note(**n) for n in packet["notes"]]
    prepared.require(len(rows) == 3 and len({n.note_id for n in rows}) == 3
                     and len({n.source_department for n in rows}) == 3)
    for n in rows:
        prepared.require(n.synthetic is True and n.note_text.strip() and n.version == "1.0"
                         and n.experiment_id == exp and n.claim_id == packet["assessment"]["claim_id"]
                         and n.note_id.startswith(exp + "-")
                         and date.fromisoformat(n.recorded_date).isoformat() == n.recorded_date)
    return prepared.canonical(packet["assessment"]), sorted(rows, key=lambda n: (n.recorded_date, n.note_id))


def verify(view, raw, exp, expected_hash):
    assessment, rows = _packet(raw, exp, expected_hash)
    prepared.require(view.experiment_id == exp and view.input_sha256 == expected_hash
                     and view.assessment == assessment and view.method in ("A", "B")
                     and view.requires_human_verification and not view.execution_authorized and view.synthetic)
    lookup = {n.note_id: n for n in rows}
    f = view.fields
    prepared.require(f.possible_explanation is None and f.preventive_suggestion is None)
    for item in (*f.key_observation, *f.evidence_and_uncertainty, f.recommended_verification):
        if item is None:
            continue
        prepared.require(bool(item.sources))
        for ref in item.sources:
            prepared.require(ref.note_id in lookup)
            n = lookup[ref.note_id]
            text = n.note_text.encode()
            prepared.require((ref.version, ref.department, ref.recorded_date)
                             == (n.version, n.source_department, n.recorded_date)
                             and 0 <= ref.start < ref.end <= len(text)
                             and text[ref.start:ref.end] == ref.quote.encode())


def _basic(rows):
    notes = tuple(Item(f"{n.source_department} · recorded {n.recorded_date} · {n.note_id}\n{n.note_text}",
                       (_cite(n),)) for n in rows)
    refs = tuple(_cite(n) for n in rows)
    return Fields(notes, (Item("Ordered by recording date. Event dates may differ.", refs),),
                  Item("Where was the authorization reference last verified?", refs)), ("chronology",)


# Each rule reports a textual signal. It cannot establish the underlying event.
_SIGNALS = {
    "incident": (r"\b(?:incident|outage|interruption)\b", "Incident mentioned"),
    "transmission": (r"\b(?:transmitted|sent|forwarded|transmission)\b", "Transmission mentioned"),
    "ack": (r"\b(?:acknowledg(?:e?ment|ed)|delivery|delivered)\b", "Delivery or acknowledgment mentioned"),
    "applied": (r"\b(?:applied|linked|posted)\b", "Application mentioned"),
    "edit": (r"\b(?:clear(?:ed|ing)|delet(?:ed|ing)|remov(?:ed|ing)|overwrote|edited)\b.{0,45}"
             r"\b(?:field|reference|number)\b", "Field change mentioned"),
    "blank": (r"\b(?:field|reference|number)\b.{0,45}\b(?:blank|missing|empty|not populated|absent)\b"
              r"|\b(?:without|missing|no)\s+(?:an? |the )?(?:authorization )?(?:reference|number)\b",
              "Missing reference reported"),
    "nonreceipt": (r"\b(?:never|not)\s+receiv(?:e|ed)\b|\bno\b.{0,45}\breceived\b",
                   "Nonreceipt reported"),
    "gap": (r"\b(?:history|logs?|transaction (?:details|records?)|audit trail)\b.{0,60}"
            r"\b(?:unavailable|missing|unknown)\b"
            r"|\bno\s+(?:transaction )?(?:history|records?|logs?)\b", "Evidence gap reported"),
}
_UNCERTAIN = re.compile(r"\b(?:no|not|never|without|unavailable|unclear|unknown|possibly|possible|"
                        r"may(?!\s+\d)|might|could|unconfirmed|uncertain|denied)\b|n['’]t\b")
_MONTHS = "january february march april may june july august september october november december".split()
_DATE = re.compile(r"\b(?:\d{4}-\d\d-\d\d|(?:" + "|".join(_MONTHS) + r") \d{1,2}(?:,? \d{4})?)\b")


def _dates(sentence):
    # Do not supply an omitted year or treat a report timestamp as the event.
    if re.search(r"\b(?:recorded|reported|reviewed|documented)\s+(?:on|between|from)\b", sentence):
        return ()
    values = []
    for match in _DATE.finditer(sentence):
        token = match.group()
        try:
            if token[0].isdigit():
                d = date.fromisoformat(token)
                values.append((d.year, d.month, d.day))
            else:
                month, day, *year = token.replace(",", "").split()
                m = _MONTHS.index(month) + 1
                y = int(year[0]) if year else None
                if y is not None:
                    date(y, m, int(day))
                elif not 1 <= int(day) <= (29 if m == 2 else monthrange(1, m)[1]):
                    return ()
                values.append((y, m, int(day)))
        except ValueError:
            return ()
    if len(values) == 2 and (not re.search(r"\b(?:between|through|until|to)\b", sentence)
                             or values[0][0] != values[1][0] or values[0] > values[1]):
        return ()
    return tuple(values) if len(values) <= 2 else ()


def _enhanced(rows):
    observations, limits, rules = [], [], []
    hits = {}
    times = {}
    for n in rows:
        for match in re.finditer(r"\S.*?(?:[.!?](?=\s|$)|$)", n.note_text, re.S):
            ref = _cite(n, *match.span())
            text = ref.quote.lower()
            uncertain = _UNCERTAIN.search(text)
            if uncertain:
                limits.append(Item("Negated or qualified wording. Check the original account.", (ref,)))
                rules.append("qualification")
            for tag, (pattern, label) in _SIGNALS.items():
                if not re.search(pattern, text):
                    continue
                if tag == "blank" and re.search(_SIGNALS["nonreceipt"][0], text):
                    continue
                if uncertain:
                    if tag not in ("blank", "gap", "nonreceipt"):
                        continue
                    if re.search(r"\b(?:possibly|possible|may(?!\s+\d)|might|could|unclear|uncertain|denied)\b"
                                 r"|(?:\b(?:not|never|no)|n['’]t)\s+(?:blank|missing|unavailable|absent|empty)\b", text):
                        continue
                hits.setdefault(tag, []).append(ref)
                rules.append(tag)
                dates = _dates(text)
                suffix = ""
                if dates:
                    suffix = " · stated date(s) " + " to ".join(m.group() for m in _DATE.finditer(text))
                    times.setdefault(tag, []).append((dates, ref))
                observations.append(Item(f"{ref.department} · recorded {ref.recorded_date} · {label}{suffix}",
                                         (ref,)))

    question = None

    def flag(code, message, refs, ask):
        nonlocal question
        rules.append(code)
        limits.append(Item(message, refs))
        if question is None:
            question = Item(ask, refs)

    # Compare only unambiguous, separate statements. Recording is at most an upper bound.
    if len(hits.get("incident", [])) == len(times.get("incident", [])) == len(hits.get("blank", [])) == 1:
        dates, incident = times["incident"][0]
        blank = hits["blank"][0]
        explicit = times.get("blank", [])
        upper = date.fromisoformat(blank.recorded_date)
        bound = explicit[0][0][-1] if explicit else (upper.year, upper.month, upper.day)
        usable = bool(explicit) or not _DATE.search(blank.quote.lower())
        if incident != blank and usable and dates[0][0] == bound[0] and bound[0] is not None:
            if dates[0] > bound:
                basis = "stated blank date" if explicit else "date the blank was recorded"
                flag("later", f"Incident date follows the {basis}.",
                     (incident, blank), "Which earlier field audit shows when the reference first went missing?")
            elif explicit and len(explicit[0][0]) == 1 and bound <= dates[-1]:
                flag("overlap", "Dates overlap. Individual impact is unverified.", (incident, blank),
                     "Does the incident log identify this update and its receipt time?")
        elif incident != blank and usable and dates[0][0] is None and not explicit:
            relation = ("later than the blank report" if dates[0][1:] > bound[1:] else
                        "within the incident window at the blank report date" if bound[1:] <= dates[-1][1:]
                        else "earlier than the blank report")
            flag("year_unknown", f"Year unspecified. Assuming the same year, timing is {relation}. "
                 "The report date does not establish the event date.", (incident, blank),
                 "Which dated incident and field logs establish the sequence and affected transactions?")

    delivery = list(dict.fromkeys(hits.get("ack", []) + hits.get("transmission", [])))
    disagreement = tuple(dict.fromkeys(ref for a in delivery for b in hits.get("nonreceipt", [])
                                        if a.department != b.department for ref in (a, b)))
    if disagreement:
        flag("accounts", "Potentially conflicting accounts. Sending and receipt are distinct stages.",
             disagreement, "Can the sender and receiver match the message ID, encounter and application time?")
    if "edit" in hits:
        flag("edit_check", "A reported change needs an audit trail.", tuple(hits["edit"]),
             "What values appear before and after the edit and at release in the field audit?")
    if "gap" in hits:
        flag("gap_check", "Transaction history cannot be assumed complete.", tuple(hits["gap"]),
             "Is an archived transaction image available to verify the last recorded value?")
    if "nonreceipt" in hits and not disagreement:
        flag("receipt_check", "Reported nonreceipt leaves the transfer status open.", tuple(hits["nonreceipt"]),
             "Which receiving log entry can confirm whether the update arrived?")
    if delivery:
        flag("handoff", "Transmission or delivery alone cannot establish application to the intended record.",
             tuple(delivery), "Does the receiving log link the message to the intended record and field value?")
    if "blank" in hits:
        flag("field_check", "The location of the gap needs verification.", tuple(hits["blank"]),
             "Which saved field value can be compared with the outbound record?")
    if "incident" in hits:
        flag("incident_check", "An incident mention does not establish individual impact.", tuple(hits["incident"]),
             "Which incident log entries identify affected transactions and dates?")
    if question is None:
        limits.append(Item("Insufficient evidence for a specific check.", tuple(_cite(n) for n in rows)))
        rules.append("abstain")
    return Fields(tuple(observations), tuple(limits), question), tuple(dict.fromkeys(rules))


def _render(method, raw, exp, expected_hash):
    prepared.require(method in ("A", "B"))
    assessment, rows = _packet(raw, exp, expected_hash)
    fields, rules = (_basic if method == "A" else _enhanced)(rows)
    view = View(method, exp, expected_hash, assessment, fields, rules)
    verify(view, raw, exp, expected_hash)
    return view


def present(method, experiment_id):
    """Trusted E.1 boundary. No caller-supplied packet, path, assessment or pin."""
    raw = prepared.read_packet(_ROOT, _PIN, experiment_id)
    view = _render(method, raw, experiment_id, prepared.digest(raw))
    prepared.require(prepared.read_packet(_ROOT, _PIN, experiment_id) == raw)
    return view
