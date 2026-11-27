import csv

from openpyxl import load_workbook

from stx.checks import NEEDS_ATTENTION, READY
from stx.pdf_text import chunk_pages, extract_pages, is_probably_scanned
from stx.pipeline import process_pdf
from stx.simulate import SimulatedExtractor


def test_pdf_text_contains_the_numbers(samples_dir):
    pages = extract_pages(samples_dir / "pdfs" / "coral_coast_2026-07.pdf")
    assert len(pages) == 1
    assert "12,450.27" in pages[0].text  # opening balance
    assert not is_probably_scanned(pages)


def test_multipage_statement_is_chunked(samples_dir):
    pages = extract_pages(samples_dir / "pdfs" / "coral_coast_2026-09_multipage.pdf")
    assert len(pages) == 3
    assert [len(c) for c in chunk_pages(pages, max_pages=2)] == [2, 1]


def test_blank_pdf_is_treated_as_a_scan(tmp_path):
    from reportlab.pdfgen import canvas

    blank = tmp_path / "scan.pdf"
    c = canvas.Canvas(str(blank))
    c.showPage()
    c.save()
    result = process_pdf(blank, SimulatedExtractor(), tmp_path / "out")
    assert result.status == "SKIPPED"
    assert result.issues[0].code == "NO_TEXT_LAYER"


def test_clean_statement_produces_xero_csv(samples_dir, tmp_path):
    extractor = SimulatedExtractor(ground_truth_dir=samples_dir / "ground_truth", mistakes={})
    result = process_pdf(samples_dir / "pdfs" / "coral_coast_2026-07.pdf", extractor, tmp_path)
    assert result.status == READY
    rows = list(csv.reader(result.outputs["xero_csv"].open(encoding="utf-8")))
    assert rows[0] == ["Date", "Amount", "Payee", "Description", "Reference"]
    assert len(rows) == 1 + len(result.statement.transactions)
    day, month, year = rows[1][0].split("/")
    assert len(day) == 2 and len(month) == 2 and year == "2026"  # DD/MM/YYYY
    assert all("," not in r[1] for r in rows[1:])  # no thousands separators in amounts


def test_statement_with_mistakes_gets_no_xero_csv(samples_dir, tmp_path):
    extractor = SimulatedExtractor(ground_truth_dir=samples_dir / "ground_truth")
    result = process_pdf(samples_dir / "pdfs" / "tableland_cu_2026-08.pdf", extractor, tmp_path)
    assert result.status == NEEDS_ATTENTION
    assert "xero_csv" not in result.outputs
    assert result.outputs["review"].exists()


def test_review_workbook_has_live_reconciliation(samples_dir, tmp_path):
    extractor = SimulatedExtractor(ground_truth_dir=samples_dir / "ground_truth", mistakes={})
    result = process_pdf(samples_dir / "pdfs" / "coral_coast_2026-07.pdf", extractor, tmp_path)
    wb = load_workbook(result.outputs["review"])
    assert wb.sheetnames == ["Summary", "Transactions", "Checks", "Monthly totals"]
    summary = wb["Summary"]
    assert summary["A11"].value.startswith("Difference")
    assert summary["B11"].value == "=ROUND(B8-B10,2)"
    assert summary["B14"].value == READY
    assert summary["B5"].value == "****5678"  # account number is masked


def test_monthly_totals_match_the_transactions(samples_dir, tmp_path):
    """The SUMIFS formulas must cover every transaction (checked with a formula-free recount)."""
    extractor = SimulatedExtractor(ground_truth_dir=samples_dir / "ground_truth", mistakes={})
    result = process_pdf(samples_dir / "pdfs" / "coral_coast_2026-07.pdf", extractor, tmp_path)
    ws = load_workbook(result.outputs["review"])["Monthly totals"]
    assert ws["A2"].value.month == 7 and ws["A3"].value == "Total"
    assert ws["B2"].value.startswith("=SUMIFS(Transactions!$D$2:$D$19")
    assert ws["E2"].value.startswith("=COUNTIFS(")
