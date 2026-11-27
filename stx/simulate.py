"""Offline stand-in for the LLM, used by `python -m stx demo` and by the tests.

It reads the known-correct answer for a sample PDF and then deliberately
introduces the kinds of mistakes an LLM makes, so you can watch the checks
catch them without an API key. NO AI CALL IS MADE.
"""
from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path

from .models import Statement
from .pdf_text import PageText

GROUND_TRUTH_DIR = Path(__file__).resolve().parent.parent / "samples" / "ground_truth"

# Which mistake to inject into which sample (keyed by PDF file stem).
DEFAULT_MISTAKES = {
    "coral_coast_2026-07": [],                                   # clean: should pass every check
    "tableland_cu_2026-08": ["flip_sign"],                       # a debit read as a credit
    "coral_coast_2026-09_multipage": ["drop_row", "misread_digit"],  # a skipped line and a 3 read as an 8
}


class SimulatedExtractor:
    name = "simulated (no AI call)"

    def __init__(self, ground_truth_dir: Path | None = None, mistakes: dict[str, list[str]] | None = None):
        self.ground_truth_dir = Path(ground_truth_dir or GROUND_TRUTH_DIR)
        self.mistakes = DEFAULT_MISTAKES if mistakes is None else mistakes

    def extract(self, pages: list[PageText], source_file: str, max_pages: int = 4) -> Statement:
        stem = Path(source_file).stem
        truth_path = self.ground_truth_dir / f"{stem}.json"
        if not truth_path.exists():
            raise FileNotFoundError(
                f"No ground truth for {stem}. The simulated extractor only works on the generated samples."
            )
        statement = Statement.from_dict(json.loads(truth_path.read_text(encoding="utf-8")), source_file=source_file)
        statement.extractor = self.name
        for mistake in self.mistakes.get(stem, []):
            _inject(statement, mistake)
        return statement


def _inject(stmt: Statement, mistake: str) -> None:
    txns = stmt.transactions
    if not txns:
        return
    if mistake == "flip_sign":
        target = next(t for t in txns[3:] if t.amount is not None and t.amount < 0)
        target.amount = -target.amount
    elif mistake == "drop_row":
        del txns[len(txns) // 2]
    elif mistake == "misread_digit":
        # Find an amount containing a '3' and turn it into an '8' (a classic OCR/LLM slip).
        for t in reversed(txns):
            text = f"{abs(t.amount):.2f}"
            if "3" in text:
                wrong = Decimal(text.replace("3", "8", 1))
                t.amount = wrong if t.amount > 0 else -wrong
                break
    else:
        raise ValueError(f"Unknown mistake: {mistake}")
