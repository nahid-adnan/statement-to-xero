"""Write the outputs: a Xero import CSV and an Excel review workbook."""
from __future__ import annotations

import csv
from datetime import datetime
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation

from .checks import ERROR, Issue
from .models import Statement

XERO_COLUMNS = ["Date", "Amount", "Payee", "Description", "Reference"]

MONEY_FORMAT = '#,##0.00;[Red]-#,##0.00'
HEADER_FILL = PatternFill("solid", fgColor="1F4E78")
ERROR_FILL = PatternFill("solid", fgColor="F8CBAD")
WARNING_FILL = PatternFill("solid", fgColor="FFE699")
OK_FILL = PatternFill("solid", fgColor="C6EFCE")


def write_xero_csv(stmt: Statement, path: Path) -> Path:
    """CSV for Xero > Bank account > Import a Statement.

    Dates are DD/MM/YYYY (Australian Xero organisations); amounts are signed with
    no thousands separators. Payee is left blank because statement narratives don't
    reliably separate the payee; the reviewer maps columns during import.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(XERO_COLUMNS)
        for t in stmt.transactions:
            writer.writerow([
                t.date.strftime("%d/%m/%Y") if t.date else "",
                f"{t.amount:.2f}" if t.amount is not None else "",
                "",
                t.description,
                t.reference or "",
            ])
    return path


def _style_header(ws, row: int, ncols: int) -> None:
    for col in range(1, ncols + 1):
        cell = ws.cell(row=row, column=col)
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = HEADER_FILL
        cell.alignment = Alignment(vertical="center", wrap_text=True)


def write_review_workbook(stmt: Statement, issues: list[Issue], status: str, path: Path) -> Path:
    """Excel workbook a human uses to review and sign off before anything goes into Xero."""
    path.parent.mkdir(parents=True, exist_ok=True)
    wb = Workbook()

    # --- Transactions sheet (built first so Summary formulas can point at it) ---
    tx = wb.active
    tx.title = "Transactions"
    headers = ["#", "Date", "Description", "Amount", "Balance (statement)", "Reference", "Page",
               "Check result", "Reviewer note", "Approved?"]
    tx.append(headers)
    _style_header(tx, 1, len(headers))
    by_row: dict[int, list[Issue]] = {}
    for issue in issues:
        if issue.row:
            by_row.setdefault(issue.row, []).append(issue)
    for i, t in enumerate(stmt.transactions, start=1):
        row_issues = by_row.get(i, [])
        result = "; ".join(f"{x.code}: {x.message}" for x in row_issues) or "OK"
        tx.append([i, t.date, t.description, t.amount, t.balance, t.reference, t.page, result, "", ""])
        r = tx.max_row
        tx.cell(r, 2).number_format = "DD/MM/YYYY"
        tx.cell(r, 4).number_format = MONEY_FORMAT
        tx.cell(r, 5).number_format = MONEY_FORMAT
        if any(x.severity == ERROR for x in row_issues):
            fill = ERROR_FILL
        elif row_issues:
            fill = WARNING_FILL
        else:
            fill = None
        if fill:
            for col in range(1, len(headers) + 1):
                tx.cell(r, col).fill = fill
    last_tx_row = max(tx.max_row, 2)
    approve = DataValidation(type="list", formula1='"Yes,No"', allow_blank=True)
    tx.add_data_validation(approve)
    approve.add(f"J2:J{last_tx_row}")
    for col, width in zip("ABCDEFGHIJ", [5, 12, 42, 13, 16, 14, 6, 60, 28, 11]):
        tx.column_dimensions[col].width = width
    tx.freeze_panes = "A2"
    tx.auto_filter.ref = f"A1:J{last_tx_row}"

    # --- Summary sheet ---
    ws = wb.create_sheet("Summary", 0)
    ws.column_dimensions["A"].width = 34
    ws.column_dimensions["B"].width = 48
    ws["A1"] = "Bank statement extraction — review sheet"
    ws["A1"].font = Font(bold=True, size=14)
    rows = [
        ("Source file", stmt.source_file),
        ("Account name", stmt.account_name or "(not found)"),
        ("Account number", stmt.masked_account),
        ("Statement period", f"{stmt.period_start:%d/%m/%Y} to {stmt.period_end:%d/%m/%Y}"
            if stmt.period_start and stmt.period_end else "(not found)"),
        ("Opening balance", stmt.opening_balance),
        ("Closing balance (statement)", stmt.closing_balance),
        ("Sum of transactions (live formula)", f"=SUM(Transactions!D2:D{last_tx_row})"),
        ("Opening + transactions (live formula)", "=B7+B9"),
        ("Difference (must be 0.00)", "=ROUND(B8-B10,2)"),
        ("Transactions", len(stmt.transactions)),
        ("Errors / warnings", f"{sum(i.severity == ERROR for i in issues)} / {sum(i.severity != ERROR for i in issues)}"),
        ("Automated status", status),
        ("Extracted by", stmt.extractor),
        ("Tokens (in / out)", f"{stmt.input_tokens} / {stmt.output_tokens}"),
        ("Extracted at", datetime.now().strftime("%d/%m/%Y %H:%M")),
        ("Reviewed by (name)", ""),
        ("Review date", ""),
    ]
    for offset, (label, value) in enumerate(rows, start=3):
        ws.cell(offset, 1, label).font = Font(bold=True)
        ws.cell(offset, 2, value)
    for r in (7, 8, 9, 10, 11):
        ws.cell(r, 2).number_format = MONEY_FORMAT
    ws["B14"].fill = OK_FILL if status.startswith("READY") else ERROR_FILL
    ws["B14"].font = Font(bold=True)
    ws["A21"] = ("Rule: nothing is imported into Xero or sent to a client until a person has "
                 "reviewed every flagged row and filled in 'Reviewed by'.")
    ws["A21"].font = Font(italic=True)
    ws.merge_cells("A21:B22")
    ws["A21"].alignment = Alignment(wrap_text=True, vertical="top")
    if stmt.notes:
        ws["A23"] = "Notes from the extractor"
        ws["A23"].font = Font(bold=True)
        for k, note in enumerate(stmt.notes, start=24):
            ws.cell(k, 1, f"• {note}")

    # --- Checks sheet ---
    ck = wb.create_sheet("Checks")
    ck.append(["Severity", "Check", "Row", "Message"])
    _style_header(ck, 1, 4)
    if not issues:
        ck.append(["OK", "ALL_CHECKS_PASSED", "", "Every running balance and the closing balance reconcile."])
    for issue in issues:
        ck.append([issue.severity, issue.code, issue.row or "", issue.message])
        ck.cell(ck.max_row, 1).fill = ERROR_FILL if issue.severity == ERROR else WARNING_FILL
    for col, width in zip("ABCD", [10, 24, 6, 110]):
        ck.column_dimensions[col].width = width
    for r in range(2, ck.max_row + 1):
        ck.cell(r, 4).alignment = Alignment(wrap_text=True, vertical="top")
    tx_msg_col = get_column_letter(8)
    for r in range(2, last_tx_row + 1):
        tx[f"{tx_msg_col}{r}"].alignment = Alignment(wrap_text=True, vertical="top")

    _add_monthly_sheet(wb, stmt, last_tx_row)
    wb.save(path)
    return path


def _add_monthly_sheet(wb: Workbook, stmt: Statement, last_tx_row: int) -> None:
    """Money in / money out per month, as live SUMIFS formulas over the Transactions sheet.

    Useful in due diligence, e.g. comparing a seller's reported monthly turnover with
    what actually went through the bank. Deposits are not the same as sales (transfers,
    loans and GST are in there too), so this is a starting point for questions, not an answer.
    """
    ws = wb.create_sheet("Monthly totals")
    ws.append(["Month", "Money in", "Money out", "Net movement", "Transactions"])
    _style_header(ws, 1, 5)
    months = sorted({(t.date.year, t.date.month) for t in stmt.transactions if t.date})
    dates = f"Transactions!$B$2:$B${last_tx_row}"
    amounts = f"Transactions!$D$2:$D${last_tx_row}"
    for year, month in months:
        r = ws.max_row + 1
        start = datetime(year, month, 1)
        end = datetime(year + (month == 12), month % 12 + 1, 1)  # first day of next month
        ws.cell(r, 1, start).number_format = "MMM YYYY"
        window = f'{dates},">="&DATE({start.year},{start.month},1),{dates},"<"&DATE({end.year},{end.month},1)'
        ws.cell(r, 2, f'=SUMIFS({amounts},{window},{amounts},">0")')
        ws.cell(r, 3, f'=-SUMIFS({amounts},{window},{amounts},"<0")')
        ws.cell(r, 4, f"=B{r}-C{r}")
        ws.cell(r, 5, f"=COUNTIFS({window})")
        for col in (2, 3, 4):
            ws.cell(r, col).number_format = MONEY_FORMAT
    if months:
        first, last = 2, ws.max_row
        total = last + 1
        ws.cell(total, 1, "Total").font = Font(bold=True)
        for col, letter in ((2, "B"), (3, "C"), (4, "D"), (5, "E")):
            cell = ws.cell(total, col, f"=SUM({letter}{first}:{letter}{last})")
            cell.font = Font(bold=True)
            if col < 5:
                cell.number_format = MONEY_FORMAT
        ws.cell(total + 2, 1, "Deposits are not the same as sales: transfers, loans and GST are included. "
                              "Use this to ask questions in due diligence, not as the answer.").font = Font(italic=True)
    for col, width in zip("ABCDE", [12, 15, 15, 15, 13]):
        ws.column_dimensions[col].width = width
