"""Data models for bank statements.

Money is always held as Decimal (never float) so that balances reconcile
to the cent. Amounts are signed: negative = money out, positive = money in.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

CENT = Decimal("0.01")


def to_money(value: Any) -> Decimal | None:
    """Convert '1,234.50', '(12.00)', '45.00 DR', 12.5 etc. to a 2-dp Decimal."""
    if value is None or (isinstance(value, str) and value.strip() == ""):
        return None
    if isinstance(value, Decimal):
        result = value
    else:
        text = str(value).strip().replace(",", "").replace("$", "").replace(" ", "")
        negative = False
        upper = text.upper()
        if upper.endswith("CR"):
            text = text[:-2]
        elif upper.endswith("DR"):
            text, negative = text[:-2], True
        if text.startswith("(") and text.endswith(")"):
            text, negative = text[1:-1], True
        try:
            result = Decimal(text)
        except InvalidOperation as exc:
            raise ValueError(f"Not a money value: {value!r}") from exc
        if negative:
            result = -abs(result)
    return result.quantize(CENT, rounding=ROUND_HALF_UP)


def to_date(value: Any) -> date | None:
    """Parse an ISO date string (YYYY-MM-DD). Returns None for blanks."""
    if value is None or (isinstance(value, str) and value.strip() == ""):
        return None
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value).strip()[:10])


def money_str(value: Decimal | None) -> str:
    return "" if value is None else f"{value:,.2f}"


@dataclass
class Transaction:
    date: date | None
    description: str
    amount: Decimal | None  # negative = money out
    balance: Decimal | None = None
    reference: str | None = None
    page: int | None = None

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Transaction":
        page = data.get("page")
        return cls(
            date=to_date(data.get("date")),
            description=str(data.get("description") or "").strip(),
            amount=to_money(data.get("amount")),
            balance=to_money(data.get("balance")),
            reference=(str(data["reference"]).strip() or None) if data.get("reference") else None,
            page=int(page) if page not in (None, "") else None,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "date": self.date.isoformat() if self.date else None,
            "description": self.description,
            "amount": str(self.amount) if self.amount is not None else None,
            "balance": str(self.balance) if self.balance is not None else None,
            "reference": self.reference,
            "page": self.page,
        }


@dataclass
class Statement:
    source_file: str
    account_name: str | None = None
    account_number: str | None = None
    period_start: date | None = None
    period_end: date | None = None
    opening_balance: Decimal | None = None
    closing_balance: Decimal | None = None
    transactions: list[Transaction] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)  # uncertainty notes from the extractor
    extractor: str = "unknown"
    input_tokens: int = 0
    output_tokens: int = 0

    @property
    def masked_account(self) -> str:
        """Only ever show the last 4 digits of an account number in outputs."""
        digits = "".join(ch for ch in (self.account_number or "") if ch.isdigit())
        return f"****{digits[-4:]}" if len(digits) >= 4 else "(not found)"

    @property
    def total_amount(self) -> Decimal:
        return sum((t.amount for t in self.transactions if t.amount is not None), Decimal("0.00"))

    @classmethod
    def from_dict(cls, data: dict[str, Any], source_file: str = "") -> "Statement":
        return cls(
            source_file=source_file or data.get("source_file", ""),
            account_name=data.get("account_name"),
            account_number=data.get("account_number"),
            period_start=to_date(data.get("period_start")),
            period_end=to_date(data.get("period_end")),
            opening_balance=to_money(data.get("opening_balance")),
            closing_balance=to_money(data.get("closing_balance")),
            transactions=[Transaction.from_dict(t) for t in data.get("transactions", [])],
            notes=list(data.get("notes", []) or []),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "source_file": self.source_file,
            "account_name": self.account_name,
            "account_number_masked": self.masked_account,
            "period_start": self.period_start.isoformat() if self.period_start else None,
            "period_end": self.period_end.isoformat() if self.period_end else None,
            "opening_balance": str(self.opening_balance) if self.opening_balance is not None else None,
            "closing_balance": str(self.closing_balance) if self.closing_balance is not None else None,
            "transactions": [t.to_dict() for t in self.transactions],
            "notes": self.notes,
            "extractor": self.extractor,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
        }
