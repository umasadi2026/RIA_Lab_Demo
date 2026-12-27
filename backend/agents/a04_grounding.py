"""WP07B. Local preparation and literal checks only. No trusted evidence output."""
import re
from dataclasses import dataclass
from datetime import date
from hashlib import sha256
from typing import Literal

from backend.contracts.a04 import A04Task, DocumentInterpretation, Passage
from backend.contracts.common import EvidenceReference
from backend.tools.documents import Page, extract_pdf_text
from backend.tools.sources import resolve_source

# Frozen WP02 manifest, docs/TEST_RESULTS.md. Only V1.0 is accepted.
_SHA256 = {
    "DOC-001": "F2EED15CF86BF1874ECE60272084B1D294A9DC9E3A61C838B64515D54FCFCB45",
    "DOC-002": "8B3766184437C57D367383F30FFE8F4C95FF924B1AF88882C0BD547EA96831FC",
    "DOC-003": "99F1683316E0829C98B5E0C3604EE593A9986293BFE73E80F0E4A91104B89198",
    "DOC-004": "3020E612D4DA4D01A216E4A3011C7C64502D15A54B74C83CEFE038A888A2D05E",
    "DOC-005": "48B102C6F024E52C7597EF0D72872B0A2603FDAFF9F8E1634AB89913D1BE9F93",
}


@dataclass(frozen=True)
class PreparedDocument:
    reference: EvidenceReference
    path: str
    digest: str | None
    status: Literal["complete", "partial", "unreadable", "technical_error"]
    pages: tuple[Page, ...] = ()
    error: str | None = None


@dataclass(frozen=True)
class Preparation:
    task: A04Task
    documents: tuple[PreparedDocument, ...]
    max_chars: int

    @property
    def limitations(self) -> tuple[str, ...]:
        issues = [f"{d.reference.source_id}:{d.error}" for d in self.documents
                  if d.status != "complete"]
        if sum(len(p.text) for d in self.documents for p in d.pages) > self.max_chars:
            issues.append("context_limit_exceeded")
        return tuple(issues)

    def context(self) -> tuple[PreparedDocument, ...]:
        if self.limitations:
            raise ValueError(self.limitations)
        return self.documents


def _prepare(ref: EvidenceReference) -> PreparedDocument:
    key = ref.source_id
    path = f"unstructured/{key}.pdf"

    def digest():
        return sha256(resolve_source(path).read_bytes()).hexdigest().upper()

    try:
        fingerprint = digest()
        if fingerprint != _SHA256[key]:
            return PreparedDocument(ref, path, None, "technical_error", error="integrity_mismatch")
        result = extract_pdf_text(key)
        if digest() != fingerprint:
            return PreparedDocument(ref, path, None, "technical_error", error="source_changed")
    except OSError:
        return PreparedDocument(ref, path, None, "technical_error", error="source_unavailable")

    pages = result.pages
    last = 0
    for page in pages:
        if (page.document_id != key or page.file_path != path or type(page.text) is not str
                or type(page.page_number) is not int or page.page_number <= last):
            return PreparedDocument(ref, path, fingerprint, "technical_error", error="invalid_page")
        last = page.page_number
    if result.status != "ok" or result.error:
        unreadable = result.error in {"empty_file", "corrupt_pdf", "encrypted_pdf",
                                      "unreadable_pdf", "no_extractable_text"}
        return PreparedDocument(ref, path, fingerprint, "unreadable" if unreadable else
                                "technical_error", pages, result.error or result.status)
    if not any(p.text.strip() for p in pages):
        return PreparedDocument(ref, path, fingerprint, "unreadable", pages, "no_text")
    if last != len(pages) or any(not p.text.strip() for p in pages):
        return PreparedDocument(ref, path, fingerprint, "partial", pages, "missing_or_blank_page")
    return PreparedDocument(ref, path, fingerprint, "complete", pages)


def prepare_documents(task: A04Task, *, max_chars: int = 32000) -> Preparation:
    task = A04Task.model_validate(task.model_dump())
    if type(max_chars) is not int or max_chars <= 0:
        raise ValueError("Positive text budget required")
    if any(ref.source_id not in _SHA256 for ref in task.documents):
        raise ValueError("Outside frozen inventory")
    return Preparation(task, tuple(map(_prepare, task.documents)), max_chars)


@dataclass(frozen=True)
class CitationCheck:
    decision_id: str
    passage: Passage
    span: tuple[int, int] | None  # zero-based half-open offsets in original page
    original: str | None
    error: str | None
    unsupported_fields: tuple[str, ...]


@dataclass(frozen=True)
class Grounding:
    preparation: Preparation
    candidates: tuple[DocumentInterpretation, ...]
    checks: tuple[CitationCheck, ...]
    gaps: tuple[str, ...]

    @property
    def verification_status(self) -> Literal["unverified"]:
        return "unverified"


def _match(text: str, literal: str):
    # Case and punctuation are significant. Avoid clipping compound identifiers.
    pattern = r"\s+".join(re.escape(word) for word in literal.split())
    return re.search(r"(?<![\w-])(?<!\w\.)" + pattern + r"(?![\w-]|\.\w)", text)


def _supported(text: str, value) -> bool:
    if isinstance(value, date):
        return any(_match(text, form) for form in
                   (value.isoformat(), f"{value.month:02}/{value.day:02}/{value.year:04}"))
    return bool(_match(text, value))


def verify_grounding(prepared: Preparation,
                     candidates: tuple[DocumentInterpretation, ...]) -> Grounding:
    """Use local prepare_documents output. Only candidates cross the untrusted boundary."""
    candidates = tuple(DocumentInterpretation.model_validate(c.model_dump()) for c in candidates)
    remaining = {r.source_id: r for r in prepared.task.documents}
    checks = []
    gaps = list(prepared.limitations)
    for candidate in candidates:
        key = candidate.document_id
        ref = remaining.pop(key, None)
        if ref is None or ref.source_version != candidate.source_version:
            raise ValueError("Duplicate or unauthorized interpretation")
        doc = next(d for d in prepared.documents if d.reference == ref)
        pages = {p.page_number: p.text for p in doc.pages}
        if candidate.outcome != "findings" or candidate.gaps or candidate.conflicts or candidate.uncertainties:
            gaps.append(f"{key}:unresolved_interpretation")
        for decision in candidate.decisions:
            if decision.intent == "ambiguous" or decision.uncertainties:
                gaps.append(f"{key}:{decision.decision_id}:uncertain")
            # A list field may be supported across several passages of this decision only.
            missing = {name: set(getattr(decision, name)) for name in ("conditions", "limitations")}
            for passage in decision.passages:
                page = passage.page
                text = pages.get(page.page_number)
                error = None
                match = None
                if doc.status not in ("complete", "partial"):
                    error = "unavailable_document"
                elif text is None:
                    error = "missing_page"
                else:
                    match = _match(text, page.excerpt)
                    if not match:
                        error = "passage_mismatch"
                unsupported = []
                for field in passage.fields:
                    if field == "intent":  # semantics always require original-page review
                        continue
                    value = getattr(decision, field)
                    values = value if isinstance(value, tuple) else (value,)
                    found = {v for v in values if match and _supported(match.group(), v)}
                    if not found:
                        unsupported.append(field)
                    if field in missing:
                        missing[field] -= found
                checks.append(CitationCheck(decision.decision_id, passage,
                                            match.span() if match else None,
                                            match.group() if match else None,
                                            error, tuple(unsupported)))
            for name, values in missing.items():
                if values:
                    gaps.append(f"{key}:{decision.decision_id}:unsupported_{name}")
    gaps.extend(f"{key}:missing_interpretation" for key in remaining)
    return Grounding(prepared, candidates, tuple(checks), tuple(gaps))
