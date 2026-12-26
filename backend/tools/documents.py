"""Read indexed V1.0 PDF text without interpreting it."""
import os
import re
import shutil
import sqlite3
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from ._instrument import _observed
from .sources import _connection, resolve_source


@dataclass(frozen=True)
class Page:
    document_id: str  # document_index primary key
    file_path: str  # original indexed path
    page_number: int
    text: str


@dataclass(frozen=True)
class Extraction:
    status: Literal["ok", "invalid_input", "not_found", "technical_failure"]
    pages: tuple[Page, ...] = ()
    error: str | None = None


def _reader() -> str | None:
    if os.name == "nt":
        git = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Git"
        for folder in ("ucrt64", "mingw64"):
            exe = git / folder / "bin/pdftotext.exe"
            if exe.is_file():
                return str(exe)
    return shutil.which("pdftotext")


def _extract(path: Path, document_id: str, reference: str) -> Extraction:
    data = path.read_bytes()
    if not data:
        return Extraction("technical_failure", error="empty_file")
    if not data.startswith(b"%PDF-") or not data.rstrip().endswith(b"%%EOF"):
        return Extraction("technical_failure", error="corrupt_pdf")
    # Reject encryption dictionaries even if an empty password would open the file.
    if re.search(rb"/Encrypt\b", data):
        return Extraction("technical_failure", error="encrypted_pdf")
    reader = _reader()
    if not reader:
        return Extraction("technical_failure", error="reader_unavailable")
    try:
        result = subprocess.run(
            [reader, "-enc", "UTF-8", "-eol", "unix", str(path), "-"],
            capture_output=True, stdin=subprocess.DEVNULL, timeout=15,
        )
    except subprocess.TimeoutExpired:
        return Extraction("technical_failure", error="reader_timeout")
    except OSError:
        return Extraction("technical_failure", error="reader_unavailable")
    diagnostic = result.stderr.lower()
    if b"password" in diagnostic or b"encrypted" in diagnostic:
        return Extraction("technical_failure", error="encrypted_pdf")
    if b"syntax error" in diagnostic or b"damaged" in diagnostic:
        return Extraction("technical_failure", error="corrupt_pdf")
    if result.returncode or diagnostic.strip():
        return Extraction("technical_failure", error="unreadable_pdf")
    try:
        texts = result.stdout.decode("utf-8").split("\f")
    except UnicodeDecodeError:
        return Extraction("technical_failure", error="unreadable_pdf")
    if len(texts) > 1 and not texts[-1].strip():
        texts.pop()  # terminal page separator
    pages = tuple(Page(document_id, reference, i, text)
                  for i, text in enumerate(texts, 1))
    if not any(page.text.strip() for page in pages):
        return Extraction("technical_failure", pages, "no_extractable_text")
    return Extraction("ok", pages)


@_observed
def extract_pdf_text(document_id: str) -> Extraction:
    """Return every page, including blank pages, in one-based source order."""
    if type(document_id) is not str or not re.fullmatch(r"DOC-[0-9]{3}", document_id):
        return Extraction("invalid_input", error="invalid_document_id")
    try:
        with _connection() as db:
            row = db.execute(
                "SELECT file_path FROM document_index WHERE document_id = ?",
                (document_id,),
            ).fetchone()
    except (sqlite3.Error, OSError):
        return Extraction("technical_failure", error="index_unavailable")
    if row is None:
        return Extraction("not_found", error="not_indexed")
    reference = row["file_path"]
    if reference != f"unstructured/{document_id}.pdf":
        return Extraction("technical_failure", error="invalid_index_path")
    try:
        return _extract(resolve_source(reference), document_id, reference)
    except FileNotFoundError:
        return Extraction("technical_failure", error="missing_pdf")
    except OSError:
        return Extraction("technical_failure", error="unreadable_pdf")
