"""Generate FICTIONAL bank statements (PDF) plus the correct answers (JSON).

All banks, businesses, account numbers and transactions here are made up.
Using synthetic data means the project can be shared publicly and the
extractor can be scored against a known answer key.

Three statements, two different layouts:
  coral_coast_2026-07            Debit / Credit columns, dates without a year
  tableland_cu_2026-08           One amount column with DR/CR, wrapped descriptions
  coral_coast_2026-09_multipage  3 pages with brought/carried-forward lines
"""
from __future__ import annotations

import json
import random
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas

OUT_PAYEES = [
    ("BUNNINGS 6342 CAIRNS", 15, 600), ("TELSTRA BPAY 77120", 89, 189), ("ERGON ENERGY BPAY", 210, 640),
    ("ATO BPAY 551000123", 900, 4200), ("PLUMBING SUPPLIES WHOLESALE", 120, 2400), ("FUEL EARLVILLE 2231", 60, 140),
    ("XERO AU SUBSCRIPTION", 65, 65), ("WAGES J CITIZEN", 850, 1400), ("ACCOUNT KEEPING FEE", 10, 10),
    ("MERCHANT FEES", 18, 75), ("OFFICE SUPPLIES CAIRNS", 12, 300), ("SUPER CLEARING HOUSE", 300, 900),
    ("INSURANCE PREMIUM DD", 140, 400),
]
IN_PAYEES = [
    ("DEPOSIT CLIENT INV-{n}", 220, 5200), ("CARD SETTLEMENT", 300, 2600), ("TRANSFER FROM SAVINGS", 1000, 5000),
    ("EFTPOS SETTLEMENT", 150, 1900),
]
WRAP_EXTRAS = ["REF {n}", "RECEIPT NO {n}", "TXN ID {n}"]


def _money(rng: random.Random, low: float, high: float) -> Decimal:
    return Decimal(f"{rng.uniform(low, high):.2f}")


def make_transactions(seed: int, start: date, end: date, count: int, opening: Decimal, wrap: bool = False) -> list[dict]:
    rng = random.Random(seed)
    days = (end - start).days
    dates = sorted(start + timedelta(days=rng.randint(0, days)) for _ in range(count))
    balance = opening
    txns = []
    for i, d in enumerate(dates):
        money_in = rng.random() < 0.33 or balance < Decimal("1500")
        name, low, high = rng.choice(IN_PAYEES if money_in else OUT_PAYEES)
        amount = _money(rng, low, high)
        if not money_in:
            amount = -amount
        description = name.format(n=1000 + i * 7)
        if wrap and rng.random() < 0.3:
            description += " " + rng.choice(WRAP_EXTRAS).format(n=rng.randint(10000, 99999))
        balance += amount
        txns.append({"date": d, "description": description, "amount": amount, "balance": balance})
    return txns


def _fmt(value: Decimal) -> str:
    return f"{value:,.2f}"


# ------------------------------------------------------------------ layout A
def draw_coral_coast(path: Path, meta: dict, opening: Decimal, txns: list[dict], rows_per_page: int = 26) -> None:
    width, height = A4
    c = canvas.Canvas(str(path), pagesize=A4)
    pages = [txns[i:i + rows_per_page] for i in range(0, len(txns), rows_per_page)] or [[]]
    balance = opening
    for page_no, rows in enumerate(pages, start=1):
        y = height - 20 * mm
        c.setFont("Helvetica-Bold", 16)
        c.drawString(20 * mm, y, "CORAL COAST BANK")
        c.setFont("Helvetica-Oblique", 7)
        c.drawRightString(width - 20 * mm, y, "SAMPLE STATEMENT - FICTITIOUS DATA FOR TESTING ONLY")
        y -= 9 * mm
        c.setFont("Helvetica", 9)
        if page_no == 1:
            for line in [
                f"Account name: {meta['account_name']}",
                f"BSB: {meta['bsb']}    Account number: {meta['account_number']}",
                f"Statement period: {meta['start']:%d %b %Y} to {meta['end']:%d %b %Y}",
            ]:
                c.drawString(20 * mm, y, line)
                y -= 5 * mm
        else:
            c.drawString(20 * mm, y, f"Account number: {meta['account_number']} (continued)")
            y -= 5 * mm
        y -= 4 * mm
        c.setFont("Helvetica-Bold", 9)
        c.drawString(20 * mm, y, "Date")
        c.drawString(38 * mm, y, "Transaction details")
        c.drawRightString(132 * mm, y, "Withdrawals ($)")
        c.drawRightString(160 * mm, y, "Deposits ($)")
        c.drawRightString(190 * mm, y, "Balance ($)")
        y -= 2 * mm
        c.line(20 * mm, y, 190 * mm, y)
        y -= 5 * mm
        c.setFont("Helvetica", 9)
        label = "OPENING BALANCE" if page_no == 1 else "BALANCE BROUGHT FORWARD"
        c.drawString(38 * mm, y, label)
        c.drawRightString(190 * mm, y, _fmt(balance))
        y -= 6 * mm
        for t in rows:
            balance = t["balance"]
            c.drawString(20 * mm, y, f"{t['date']:%d %b}")
            c.drawString(38 * mm, y, t["description"])
            if t["amount"] < 0:
                c.drawRightString(132 * mm, y, _fmt(-t["amount"]))
            else:
                c.drawRightString(160 * mm, y, _fmt(t["amount"]))
            c.drawRightString(190 * mm, y, _fmt(balance))
            y -= 6 * mm
        c.setFont("Helvetica-Bold", 9)
        label = "CLOSING BALANCE" if page_no == len(pages) else "BALANCE CARRIED FORWARD"
        c.drawString(38 * mm, y, label)
        c.drawRightString(190 * mm, y, _fmt(balance))
        c.setFont("Helvetica", 8)
        c.drawCentredString(width / 2, 12 * mm, f"Page {page_no} of {len(pages)}")
        c.showPage()
    c.save()


# ------------------------------------------------------------------ layout B
def _drcr(value: Decimal) -> str:
    return f"{abs(value):,.2f} {'DR' if value < 0 else 'CR'}"


def draw_tableland(path: Path, meta: dict, opening: Decimal, txns: list[dict]) -> None:
    width, height = A4
    c = canvas.Canvas(str(path), pagesize=A4)
    y = height - 18 * mm
    c.setFont("Times-Bold", 15)
    c.drawString(18 * mm, y, "Tableland Credit Union")
    c.setFont("Times-Italic", 7)
    c.drawRightString(width - 18 * mm, y, "Sample only - all names and numbers are fictitious")
    y -= 8 * mm
    c.setFont("Times-Roman", 9.5)
    for line in [
        f"Member: {meta['account_name']}",
        f"Everyday Business Account   Acc No. {meta['account_number']}",
        f"Statement from {meta['start']:%d/%m/%Y} to {meta['end']:%d/%m/%Y}",
    ]:
        c.drawString(18 * mm, y, line)
        y -= 5 * mm
    y -= 5 * mm
    c.setFont("Times-Bold", 9.5)
    c.drawString(18 * mm, y, "Date")
    c.drawString(36 * mm, y, "Description")
    c.drawRightString(158 * mm, y, "Amount")
    c.drawRightString(192 * mm, y, "Balance")
    y -= 6 * mm
    c.setFont("Times-Roman", 9.5)
    c.drawString(36 * mm, y, "Opening Balance")
    c.drawRightString(192 * mm, y, _drcr(opening))
    y -= 6 * mm
    for t in txns:
        words = t["description"].split(" ")
        first, second = t["description"], ""
        if len(t["description"]) > 30:  # wrap long descriptions onto a second line
            first = " ".join(words[: len(words) // 2])
            second = " ".join(words[len(words) // 2:])
        c.drawString(18 * mm, y, f"{t['date']:%d/%m/%y}")
        c.drawString(36 * mm, y, first)
        c.drawRightString(158 * mm, y, _drcr(t["amount"]))
        c.drawRightString(192 * mm, y, _drcr(t["balance"]))
        y -= 4.5 * mm
        if second:
            c.drawString(36 * mm, y, second)
            y -= 4.5 * mm
        y -= 1.5 * mm
    c.setFont("Times-Bold", 9.5)
    c.drawString(36 * mm, y, "Closing Balance")
    c.drawRightString(192 * mm, y, _drcr(txns[-1]["balance"] if txns else opening))
    c.showPage()
    c.save()


# ------------------------------------------------------------------ main
SPECS = [
    dict(stem="coral_coast_2026-07", layout="A", seed=7, count=18, opening=Decimal("12450.27"),
         meta=dict(account_name="REEFSIDE PLUMBING PTY LTD (SAMPLE)", bsb="999-001", account_number="1234 5678",
                   start=date(2026, 7, 1), end=date(2026, 7, 31))),
    dict(stem="tableland_cu_2026-08", layout="B", seed=8, count=20, opening=Decimal("4210.55"),
         meta=dict(account_name="ATHERTON FEED & HAY (SAMPLE)", bsb="", account_number="88-776655",
                   start=date(2026, 8, 1), end=date(2026, 8, 31))),
    dict(stem="coral_coast_2026-09_multipage", layout="A", seed=9, count=70, opening=Decimal("8733.90"),
         meta=dict(account_name="CASSOWARY CAFE PTY LTD (SAMPLE)", bsb="999-002", account_number="8765 4321",
                   start=date(2026, 9, 1), end=date(2026, 9, 30))),
]


def generate_all(base: Path) -> list[Path]:
    base = Path(base)
    (base / "pdfs").mkdir(parents=True, exist_ok=True)
    (base / "ground_truth").mkdir(parents=True, exist_ok=True)
    created = []
    for spec in SPECS:
        meta = spec["meta"]
        txns = make_transactions(spec["seed"], meta["start"], meta["end"], spec["count"], spec["opening"],
                                 wrap=spec["layout"] == "B")
        pdf_path = base / "pdfs" / f"{spec['stem']}.pdf"
        if spec["layout"] == "A":
            draw_coral_coast(pdf_path, meta, spec["opening"], txns)
        else:
            draw_tableland(pdf_path, meta, spec["opening"], txns)
        truth = {
            "account_name": meta["account_name"],
            "account_number": meta["account_number"],
            "period_start": meta["start"].isoformat(),
            "period_end": meta["end"].isoformat(),
            "opening_balance": str(spec["opening"]),
            "closing_balance": str(txns[-1]["balance"] if txns else spec["opening"]),
            "transactions": [
                {"date": t["date"].isoformat(), "description": t["description"],
                 "amount": str(t["amount"]), "balance": str(t["balance"]), "reference": None, "page": None}
                for t in txns
            ],
            "notes": [],
        }
        truth_path = base / "ground_truth" / f"{spec['stem']}.json"
        truth_path.write_text(json.dumps(truth, indent=2), encoding="utf-8")
        created += [pdf_path, truth_path]
    return created


if __name__ == "__main__":
    for p in generate_all(Path(__file__).resolve().parent):
        print(f"created {p}")
