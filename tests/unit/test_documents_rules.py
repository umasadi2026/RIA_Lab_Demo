import json
import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from backend.tools import sources
from backend.tools.documents import extract_pdf_text
from backend.tools.rules import calculate_exposure, get_payer_rules


def fixture_pdf(first="Alpha", second="Beta"):
    """Two synthetic pages with a standard font and independent xref offsets."""
    objects = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        "<< /Type /Pages /Kids [4 0 R 6 0 R] /Count 2 >>",
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    for index, text in enumerate((first, second)):
        objects.append("<< /Type /Page /Parent 2 0 R /MediaBox [0 0 400 400] "
                       "/Resources << /Font << /F1 3 0 R >> >> "
                       f"/Contents {5 + index * 2} 0 R >>")
        stream = f"BT /F1 12 Tf 40 80 Td ({text}) Tj ET\n"
        objects.append(f"<< /Length {len(stream)} >>\nstream\n{stream}endstream")
    pdf = "%PDF-1.4\n"
    offsets = []
    for i, obj in enumerate(objects, 1):
        offsets.append(len(pdf))
        pdf += f"{i} 0 obj\n{obj}\nendobj\n"
    start = len(pdf)
    pdf += "xref\n0 8\n0000000000 65535 f \n"
    pdf += "".join(f"{offset:010} 00000 n \n" for offset in offsets)
    pdf += f"trailer\n<< /Size 8 /Root 1 0 R >>\nstartxref\n{start}\n%%EOF\n"
    return pdf.encode("ascii")


class LocalFixture(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(patch.object(sources, "_ROOT", root))
        self.data = root / "data"


class DocumentTests(LocalFixture):
    def setUp(self):
        super().setUp()
        self.db = self.data / "sources/healthcare_sources.db"
        self.db.parent.mkdir(parents=True)
        self.pdf = self.data / "documents/DOC-001.pdf"
        self.pdf.parent.mkdir()
        with closing(sqlite3.connect(self.db)) as db:
            db.executescript("""
                CREATE TABLE document_index(document_id TEXT PRIMARY KEY, file_path TEXT);
                INSERT INTO document_index VALUES ('DOC-001','unstructured/DOC-001.pdf'),
                  ('DOC-002','../escape.pdf'), ('DOC-003','unstructured/DOC-001.pdf');
            """)

    def test_pages(self):
        self.pdf.write_bytes(fixture_pdf())
        result = extract_pdf_text("DOC-001")
        self.assertEqual(result.status, "ok", result.error)
        self.assertEqual([(p.page_number, p.text.strip()) for p in result.pages],
                         [(1, "Alpha"), (2, "Beta")])
        for page in result.pages:
            self.assertEqual(page.document_id, "DOC-001")
            self.assertEqual(page.file_path, "unstructured/DOC-001.pdf")

    def test_blank_page(self):
        self.pdf.write_bytes(fixture_pdf("", "Second"))
        pages = extract_pdf_text("DOC-001").pages
        self.assertEqual(pages[1].page_number, 2)
        self.assertEqual(pages[1].text.strip(), "Second")

    def test_no_text(self):
        self.pdf.write_bytes(fixture_pdf("", ""))
        self.assertEqual(extract_pdf_text("DOC-001").error, "no_extractable_text")

    def test_paths(self):
        for bad in [None, str(self.pdf), "../DOC-001", "DOC-001' OR 1=1"]:
            self.assertEqual(extract_pdf_text(bad).status, "invalid_input")
        for bad in ["DOC-002", "DOC-003"]:
            self.assertEqual(extract_pdf_text(bad).error, "invalid_index_path")

    def test_missing(self):
        self.assertEqual(extract_pdf_text("DOC-999").status, "not_found")
        self.assertEqual(extract_pdf_text("DOC-001").error, "missing_pdf")
        self.db.unlink()
        self.assertEqual(extract_pdf_text("DOC-001").error, "index_unavailable")

    def test_bad_files(self):
        for data, error in [(b"", "empty_file"), (b"broken", "corrupt_pdf"),
                            (b"%PDF-1.4\n/Encrypt 8 0 R\n%%EOF", "encrypted_pdf")]:
            self.pdf.write_bytes(data)
            self.assertEqual(extract_pdf_text("DOC-001").error, error)

    def test_read_denied(self):
        self.pdf.write_bytes(fixture_pdf())
        with patch.object(Path, "read_bytes", side_effect=PermissionError):
            self.assertEqual(extract_pdf_text("DOC-001").error, "unreadable_pdf")

    def test_missing_reader(self):
        self.pdf.write_bytes(fixture_pdf())
        with patch("backend.tools.documents._reader", return_value=None):
            self.assertEqual(extract_pdf_text("DOC-001").error, "reader_unavailable")


class RuleTests(LocalFixture):
    def setUp(self):
        super().setUp()
        self.path = self.data / "registries/business_rules.json"
        self.path.parent.mkdir(parents=True)
        self.entry = dict(id="BR77", name="Fixture", condition="A > B", action="Check")
        self.path.write_text(json.dumps({"version": "1.0", "rules": [self.entry]}))

    def test_fidelity(self):
        rule, = get_payer_rules("BR77").rules
        self.assertEqual({k: getattr(rule, k) for k in self.entry}, self.entry)
        self.assertEqual(rule.source, "data/registries/business_rules.json")
        self.assertEqual(rule.version, "1.0")
        self.assertEqual(get_payer_rules().rules, (rule,))

    def test_identifiers(self):
        self.assertEqual(get_payer_rules("BR78").status, "not_found")
        for bad in ["BR1", "", 2, "../BR77"]:
            self.assertEqual(get_payer_rules(bad).status, "invalid_input")

    def test_registry_errors(self):
        self.path.write_text("broken")
        self.assertEqual(get_payer_rules().error, "invalid_registry")
        self.path.unlink()
        self.assertEqual(get_payer_rules().error, "registry_unavailable")


class FinancialTests(unittest.TestCase):
    def test_exact_arithmetic(self):
        for expected, paid, exposure in [(0, 0, 0), (15, 0, 15), (5, 6, 0),
                                         (50001, 1, 50000), (10**20, 1, 10**20-1)]:
            result = calculate_exposure(expected, paid)
            self.assertEqual(result.status, "ok")
            self.assertEqual(result.potential_exposure_cents, exposure)

    def test_missing(self):
        for args in [(None, 0), (0, None), (None, None)]:
            result = calculate_exposure(*args)
            self.assertEqual(result.status, "missing_input")
            self.assertIsNone(result.potential_exposure_cents)

    def test_invalid(self):
        for bad in [-1, True, 3.5, "0"]:
            for args in [(bad, 0), (0, bad)]:
                result = calculate_exposure(*args)
                self.assertEqual(result.status, "invalid_input")
                self.assertIsNone(result.potential_exposure_cents)


class FrozenSmoke(unittest.TestCase):
    def test_pdf_pages(self):
        for i in range(1, 6):
            with self.subTest(number=i):
                result = extract_pdf_text(f"DOC-{i:03}")
                self.assertEqual(result.status, "ok", result.error)
                page, = result.pages
                self.assertEqual(page.page_number, 1)
                self.assertIn(page.document_id, page.text)

    def test_registry(self):
        path = sources.resolve_source("configuration/business_rules.json")
        registry = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(registry["exposure_formula"],
                         "max(0, expected_payment_cents - paid_amount_cents)")
        self.assertEqual(len(get_payer_rules().rules), len(registry["rules"]))
        for entry in registry["rules"]:
            rule, = get_payer_rules(entry["id"]).rules
            self.assertEqual({k: getattr(rule, k) for k in entry}, entry)

    def test_financial(self):
        from backend.tools.claims import get_claim
        from backend.tools.structured import get_remittance

        claim = get_claim("CLM-001").claim
        payment, = get_remittance(claim.claim_id).matches
        expected, paid = claim.expected_payment_cents, payment.record.paid_amount_cents
        self.assertEqual(calculate_exposure(expected, paid).potential_exposure_cents,
                         max(0, expected - paid))
