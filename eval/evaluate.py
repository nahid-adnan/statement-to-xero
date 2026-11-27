"""Score the Claude extractor against the answer key for the sample statements.

    python eval/evaluate.py                     # default model
    python eval/evaluate.py --model claude-sonnet-5-5

Needs ANTHROPIC_API_KEY (in .env). Writes a markdown report to eval/results/.
Measures what matters for an accounting firm:
  * did we find every transaction (recall) and invent none (precision)?
  * is every amount exactly right (to the cent) and every date right?
  * did the statement reconcile, and did the checks flag the problems?
"""
from __future__ import annotations

import argparse
import difflib
import json
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from stx.checks import ERROR, run_checks  # noqa: E402
from stx.cli import load_dotenv  # noqa: E402
from stx.llm import ClaudeExtractor, ExtractionError  # noqa: E402
from stx.models import Statement  # noqa: E402
from stx.pdf_text import extract_pages, full_text  # noqa: E402


def score(predicted: Statement, truth: Statement) -> dict:
    """Match predicted transactions to the answer key on (date, amount), then (amount) only."""
    unmatched = list(range(len(predicted.transactions)))
    exact = amount_only = 0
    similarities = []
    for t in truth.transactions:
        hit = next((j for j in unmatched if predicted.transactions[j].amount == t.amount
                    and predicted.transactions[j].date == t.date), None)
        if hit is not None:
            exact += 1
        else:
            hit = next((j for j in unmatched if predicted.transactions[j].amount == t.amount), None)
            if hit is not None:
                amount_only += 1
        if hit is not None:
            unmatched.remove(hit)
            similarities.append(difflib.SequenceMatcher(
                None, t.description.lower(), predicted.transactions[hit].description.lower()).ratio())
    matched = exact + amount_only
    n_truth, n_pred = len(truth.transactions), len(predicted.transactions)
    return {
        "truth_txns": n_truth,
        "predicted_txns": n_pred,
        "recall": matched / n_truth if n_truth else 1.0,
        "precision": matched / n_pred if n_pred else 1.0,
        "date_accuracy": exact / matched if matched else 0.0,
        "description_similarity": sum(similarities) / len(similarities) if similarities else 0.0,
        "opening_ok": predicted.opening_balance == truth.opening_balance,
        "closing_ok": predicted.closing_balance == truth.closing_balance,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", default=None)
    parser.add_argument("--max-pages", type=int, default=4)
    args = parser.parse_args()
    load_dotenv()
    try:
        extractor = ClaudeExtractor(model=args.model)
    except ExtractionError as exc:
        print(f"Error: {exc}")
        return 1

    pdf_dir, truth_dir = ROOT / "samples" / "pdfs", ROOT / "samples" / "ground_truth"
    if not any(pdf_dir.glob("*.pdf")):
        print("No samples yet. Run: python -m stx samples")
        return 1

    rows = []
    for pdf in sorted(pdf_dir.glob("*.pdf")):
        print(f"Evaluating {pdf.name} ...")
        truth = Statement.from_dict(json.loads((truth_dir / f"{pdf.stem}.json").read_text(encoding="utf-8")))
        pages = extract_pages(pdf)
        predicted = extractor.extract(pages, pdf.name, max_pages=args.max_pages)
        issues = run_checks(predicted, source_text=full_text(pages))
        s = score(predicted, truth)
        s.update(file=pdf.name, errors=sum(i.severity == ERROR for i in issues),
                 tokens=predicted.input_tokens + predicted.output_tokens)
        rows.append(s)

    lines = [
        f"# Evaluation — {extractor.model}",
        f"Run: {datetime.now():%Y-%m-%d %H:%M}  ·  samples: {len(rows)} fictional statements",
        "",
        "| File | Txns (truth/found) | Recall | Precision | Dates right | Description sim. | Opening/Closing | Check errors | Tokens |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        lines.append(
            f"| {r['file']} | {r['truth_txns']}/{r['predicted_txns']} | {r['recall']:.1%} | {r['precision']:.1%} | "
            f"{r['date_accuracy']:.1%} | {r['description_similarity']:.2f} | "
            f"{'✓' if r['opening_ok'] else '✗'}/{'✓' if r['closing_ok'] else '✗'} | {r['errors']} | {r['tokens']:,} |"
        )
    report = "\n".join(lines) + "\n"
    out_dir = ROOT / "eval" / "results"
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"results_{extractor.model}_{datetime.now():%Y%m%d_%H%M}.md"
    out.write_text(report, encoding="utf-8")
    print("\n" + report)
    print(f"Saved {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
