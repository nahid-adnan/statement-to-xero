"""Extract structured statement data with the Claude API.

Design choices:
* Tool use with a forced tool call gives a JSON object that matches a schema,
  instead of free text that has to be parsed.
* The model is told to copy numbers exactly and to leave a field null when
  unsure. It is never trusted blindly: every result goes through checks.py.
* Rate limits (429), overloads and network errors are retried with
  exponential backoff, honouring the server's retry-after header.
"""
from __future__ import annotations

import os
import random
import time
from typing import Any, Callable

from .models import Statement, Transaction, to_date, to_money
from .pdf_text import PageText, chunk_pages, render_for_prompt

DEFAULT_MODEL = "claude-haiku-5-5"  # cheapest current model; override with STX_MODEL

SYSTEM_PROMPT = """You extract data from Australian bank statements for an accounting firm.
Rules:
- Copy every number exactly as printed. Never calculate, round or guess a value.
- amount is signed: money OUT of the account (debits, withdrawals, fees) is negative;
  money IN (credits, deposits) is positive. Use the column headings (Debit/Credit,
  Withdrawals/Deposits) or DR/CR markers to decide the sign.
- balance is the running balance printed on the same line, as a signed number
  (an overdrawn balance is negative). Use null if no balance is printed on that line.
- "Opening balance", "Balance brought forward" and "Balance carried forward" lines are
  NOT transactions. Report opening and closing balances in their own fields.
- A description that wraps onto a second line belongs to the same transaction: join it.
- Dates must be ISO format YYYY-MM-DD. Australian statements print day before month.
- If you cannot read a value with confidence, use null and explain in notes.
  A null is fixed by a human in minutes; a wrong number can reach a tax return."""

STATEMENT_TOOL: dict[str, Any] = {
    "name": "record_statement",
    "description": "Record the header details and every transaction found on these statement pages.",
    "input_schema": {
        "type": "object",
        "properties": {
            "account_name": {"type": ["string", "null"]},
            "account_number": {"type": ["string", "null"], "description": "Account number as printed"},
            "period_start": {"type": ["string", "null"], "description": "YYYY-MM-DD"},
            "period_end": {"type": ["string", "null"], "description": "YYYY-MM-DD"},
            "opening_balance": {"type": ["number", "null"]},
            "closing_balance": {"type": ["number", "null"]},
            "transactions": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "date": {"type": ["string", "null"], "description": "YYYY-MM-DD"},
                        "description": {"type": "string"},
                        "amount": {"type": ["number", "null"], "description": "Negative = money out"},
                        "balance": {"type": ["number", "null"]},
                        "reference": {"type": ["string", "null"]},
                        "page": {"type": ["integer", "null"]},
                    },
                    "required": ["date", "description", "amount", "balance", "page"],
                },
            },
            "notes": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Anything you were unsure about",
            },
        },
        "required": ["opening_balance", "closing_balance", "transactions", "notes"],
    },
}


class ExtractionError(RuntimeError):
    """Raised when extraction cannot be completed (bad key, bad response, retries exhausted)."""


def _retryable_errors() -> tuple[type[BaseException], ...]:
    import anthropic

    names = ["RateLimitError", "APIConnectionError", "InternalServerError", "OverloadedError", "ServiceUnavailableError"]
    return tuple(getattr(anthropic, n) for n in names if hasattr(anthropic, n))


def _retry_after_seconds(exc: BaseException) -> float | None:
    response = getattr(exc, "response", None)
    headers = getattr(response, "headers", None)
    if not headers:
        return None
    value = headers.get("retry-after")
    try:
        return float(value) if value is not None else None
    except ValueError:
        return None


class ClaudeExtractor:
    name = "claude"

    def __init__(
        self,
        model: str | None = None,
        api_key: str | None = None,
        client: Any = None,
        max_retries: int = 5,
        max_tokens: int = 8000,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.model = model or os.getenv("STX_MODEL") or DEFAULT_MODEL
        self.max_retries = max_retries
        self.max_tokens = max_tokens
        self._sleep = sleep
        if client is None:
            import anthropic

            key = api_key or os.getenv("ANTHROPIC_API_KEY")
            if not key:
                raise ExtractionError(
                    "ANTHROPIC_API_KEY is not set. Copy .env.example to .env and add your key "
                    "(or run `python -m stx demo` for the offline demo)."
                )
            # We do our own retries below, so turn off the SDK's built-in ones.
            client = anthropic.Anthropic(api_key=key, max_retries=0)
        self.client = client
        self.name = f"claude:{self.model}"

    # ---- API call with retries -------------------------------------------------
    def _create_with_retry(self, **kwargs: Any) -> Any:
        import anthropic

        retryable = _retryable_errors()
        for attempt in range(self.max_retries + 1):
            try:
                return self.client.messages.create(**kwargs)
            except retryable as exc:
                if attempt == self.max_retries:
                    raise ExtractionError(f"Gave up after {attempt + 1} attempts: {exc}") from exc
                wait = _retry_after_seconds(exc)
                if wait is None:
                    wait = min(60.0, 2.0 ** attempt) + random.uniform(0, 0.5)
                print(f"  ! {type(exc).__name__}; retrying in {wait:.1f}s (attempt {attempt + 1}/{self.max_retries})")
                self._sleep(wait)
            except anthropic.AuthenticationError as exc:
                raise ExtractionError("The API key was rejected. Check ANTHROPIC_API_KEY in your .env file.") from exc
            except anthropic.BadRequestError as exc:
                raise ExtractionError(f"The API rejected the request: {exc}") from exc
        raise ExtractionError("unreachable")  # pragma: no cover

    # ---- One chunk of pages ------------------------------------------------------
    def _extract_chunk(self, pages: list[PageText], total_pages: int) -> tuple[dict[str, Any], int, int]:
        first, last = pages[0].number, pages[-1].number
        position = (
            f"These are pages {first}-{last} of {total_pages}. Only list transactions printed on these pages."
            if total_pages > 1
            else "This is the whole statement."
        )
        response = self._create_with_retry(
            model=self.model,
            max_tokens=self.max_tokens,
            system=SYSTEM_PROMPT,
            tools=[STATEMENT_TOOL],
            tool_choice={"type": "tool", "name": STATEMENT_TOOL["name"]},
            messages=[{"role": "user", "content": f"{position}\n\n{render_for_prompt(pages)}"}],
        )
        if getattr(response, "stop_reason", None) == "max_tokens":
            raise ExtractionError(
                f"Response was cut off on pages {first}-{last}. Lower --max-pages so each call is smaller."
            )
        for block in response.content:
            if getattr(block, "type", None) == "tool_use" and block.name == STATEMENT_TOOL["name"]:
                usage = getattr(response, "usage", None)
                return (
                    dict(block.input),
                    getattr(usage, "input_tokens", 0) or 0,
                    getattr(usage, "output_tokens", 0) or 0,
                )
        raise ExtractionError("The model did not return structured data.")

    # ---- Whole statement -----------------------------------------------------------
    def extract(self, pages: list[PageText], source_file: str, max_pages: int = 4) -> Statement:
        statement = Statement(source_file=source_file, extractor=self.name)
        chunks = chunk_pages(pages, max_pages=max_pages)
        for index, chunk in enumerate(chunks):
            data, tokens_in, tokens_out = self._extract_chunk(chunk, total_pages=len(pages))
            statement.input_tokens += tokens_in
            statement.output_tokens += tokens_out
            # Header fields: keep the first non-empty value we see ...
            for attr in ("account_name", "account_number"):
                if getattr(statement, attr) is None and data.get(attr):
                    setattr(statement, attr, str(data[attr]).strip())
            if statement.period_start is None:
                statement.period_start = to_date(data.get("period_start"))
            if statement.period_end is None:
                statement.period_end = to_date(data.get("period_end"))
            if index == 0:
                statement.opening_balance = to_money(data.get("opening_balance"))
            # ... except the closing balance, which comes from the last page that shows one.
            closing = to_money(data.get("closing_balance"))
            if closing is not None:
                statement.closing_balance = closing
            for raw in data.get("transactions", []) or []:
                txn = Transaction.from_dict(raw)
                if txn.page is None:
                    txn.page = chunk[0].number
                statement.transactions.append(txn)
            statement.notes.extend(str(n) for n in data.get("notes", []) or [] if str(n).strip())
        return statement
