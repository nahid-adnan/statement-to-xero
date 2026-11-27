"""Deterministic checks that catch extraction mistakes before a human sees the data.

An LLM can misread a digit, flip a sign, skip a line or invent a number.
Bank statements carry their own proof of correctness: every running balance
and the closing balance must add up to the cent. So the rule is simple:
if the numbers don't tie out, the file is not ready for Xero.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal

from .models import Statement, money_str

ERROR = "ERROR"      # blocks the Xero CSV
WARNING = "WARNING"  # reviewer should look, but the numbers still reconcile

READY = "READY FOR REVIEW"
NEEDS_ATTENTION = "NEEDS ATTENTION"


@dataclass
class Issue:
    severity: str
    code: str
    message: str
    row: int | None = None  # 1-based transaction number

    def to_dict(self) -> dict:
        return {"severity": self.severity, "code": self.code, "message": self.message, "row": self.row}


def _amount_forms(value: Decimal) -> set[str]:
    a = abs(value)
    return {f"{a:,.2f}", f"{a:.2f}"}


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip().lower()


def run_checks(stmt: Statement, source_text: str | None = None) -> list[Issue]:
    issues: list[Issue] = []
    txns = stmt.transactions

    # 1. Header values needed to reconcile.
    if stmt.opening_balance is None:
        issues.append(Issue(ERROR, "NO_OPENING_BALANCE", "Opening balance not found, so the statement cannot be reconciled."))
    if stmt.closing_balance is None:
        issues.append(Issue(ERROR, "NO_CLOSING_BALANCE", "Closing balance not found, so the statement cannot be reconciled."))
    if not txns:
        issues.append(Issue(WARNING, "NO_TRANSACTIONS", "No transactions were found. Check that this is a bank statement."))

    # 2. Every line needs a date and an amount.
    for i, t in enumerate(txns, start=1):
        if t.date is None:
            issues.append(Issue(ERROR, "MISSING_DATE", "Date could not be read.", i))
        if t.amount is None:
            issues.append(Issue(ERROR, "MISSING_AMOUNT", "Amount could not be read.", i))
        if not t.description:
            issues.append(Issue(WARNING, "MISSING_DESCRIPTION", "Description is blank.", i))

    # 3. Running balance: previous balance + this amount must equal the printed balance.
    previous = stmt.opening_balance
    for i, t in enumerate(txns, start=1):
        if t.amount is None:
            previous = t.balance  # can't compute; resync to the printed balance (may be None)
            continue
        if t.balance is not None and previous is not None:
            expected = previous + t.amount
            if expected != t.balance:
                if previous - t.amount == t.balance:
                    issues.append(Issue(ERROR, "SIGN_REVERSED",
                        f"Amount {money_str(t.amount)} looks like it has the wrong sign "
                        f"(money in vs money out).", i))
                else:
                    gap = t.balance - expected
                    issues.append(Issue(ERROR, "BALANCE_MISMATCH",
                        f"Running balance should be {money_str(expected)} but the statement shows "
                        f"{money_str(t.balance)} (out by {money_str(gap)}). Either this line's amount was misread, "
                        f"or a line worth {money_str(gap)} is missing just above it.", i))
            previous = t.balance  # resync so one mistake doesn't flag every line after it
        elif t.balance is not None:
            previous = t.balance
        elif previous is not None:
            previous = previous + t.amount

    # 4. The whole statement must tie out: opening + sum of transactions = closing.
    if stmt.opening_balance is not None and stmt.closing_balance is not None and all(t.amount is not None for t in txns):
        computed = stmt.opening_balance + stmt.total_amount
        if computed != stmt.closing_balance:
            issues.append(Issue(ERROR, "DOES_NOT_RECONCILE",
                f"Opening {money_str(stmt.opening_balance)} + transactions {money_str(stmt.total_amount)} = "
                f"{money_str(computed)}, but the closing balance is {money_str(stmt.closing_balance)} "
                f"(out by {money_str(stmt.closing_balance - computed)})."))

    # 5. Dates inside the statement period and in date order.
    for i, t in enumerate(txns, start=1):
        if t.date and stmt.period_start and stmt.period_end and not (stmt.period_start <= t.date <= stmt.period_end):
            issues.append(Issue(WARNING, "DATE_OUTSIDE_PERIOD",
                f"{t.date:%d/%m/%Y} is outside the statement period. Day and month may be swapped.", i))
    for i in range(1, len(txns)):
        a, b = txns[i - 1].date, txns[i].date
        if a and b and b < a:
            issues.append(Issue(WARNING, "DATE_ORDER", "Date is earlier than the line above. Check the date was read correctly.", i + 1))

    # 6. Possible duplicate extraction: same date, amount, description AND balance.
    seen: dict[tuple, int] = {}
    for i, t in enumerate(txns, start=1):
        key = (t.date, t.amount, _norm(t.description), t.balance)
        if key in seen and t.balance is not None:
            issues.append(Issue(WARNING, "POSSIBLE_DUPLICATE", f"Identical to row {seen[key]} (including balance).", i))
        seen.setdefault(key, i)

    # 7. Hallucination guard: every amount must literally appear in the PDF text.
    if source_text:
        for i, t in enumerate(txns, start=1):
            if t.amount is not None and not any(form in source_text for form in _amount_forms(t.amount)):
                issues.append(Issue(WARNING, "AMOUNT_NOT_IN_SOURCE",
                    f"{money_str(abs(t.amount))} does not appear anywhere in the PDF text.", i))

    return issues


def status_for(issues: list[Issue]) -> str:
    return NEEDS_ATTENTION if any(i.severity == ERROR for i in issues) else READY
