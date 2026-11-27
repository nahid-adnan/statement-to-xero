"""Command line interface.

  python -m stx samples                 # create the fictional sample statements
  python -m stx demo                    # offline demo: simulated mistakes, no API key needed
  python -m stx extract samples/pdfs    # real run with Claude (needs ANTHROPIC_API_KEY)
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from .pipeline import Result, find_pdfs, process_pdf

ROOT = Path(__file__).resolve().parent.parent


def load_dotenv(path: Path = ROOT / ".env") -> None:
    """Tiny .env reader so the API key never has to be typed into code."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def print_results(results: list[Result]) -> None:
    print()
    print(f"{'File':<38} {'Status':<18} {'Txns':>5} {'Errors':>7} {'Warnings':>9}")
    print("-" * 81)
    for r in results:
        n = len(r.statement.transactions) if r.statement else 0
        print(f"{r.pdf.name:<38} {r.status:<18} {n:>5} {r.errors:>7} {r.warnings:>9}")
        for issue in r.issues:
            where = f"row {issue.row}: " if issue.row else ""
            print(f"    {issue.severity:<7} {issue.code:<20} {where}{issue.message}")
        for kind, path in r.outputs.items():
            print(f"    -> {kind:<9} {path}")
    print()


def run(pdfs: list[Path], extractor, out: Path, max_pages: int, force: bool) -> int:
    if not pdfs:
        print("No PDF files found.")
        return 1
    results = []
    for pdf in pdfs:
        print(f"Processing {pdf.name} ...")
        results.append(process_pdf(pdf, extractor, out, max_pages=max_pages, force=force))
    print_results(results)
    return 0 if all(r.errors == 0 for r in results) else 2


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="stx", description="PDF bank statements -> checked, Xero-ready CSV")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("samples", help="Generate fictional sample statements in samples/pdfs")

    demo = sub.add_parser("demo", help="Offline demo with simulated extraction mistakes (no API key)")
    demo.add_argument("--out", type=Path, default=ROOT / "output_demo")

    ext = sub.add_parser("extract", help="Extract PDFs with Claude")
    ext.add_argument("target", type=Path, help="A PDF file or a folder of PDFs")
    ext.add_argument("--out", type=Path, default=ROOT / "output")
    ext.add_argument("--model", default=None, help="Claude model ID (default: STX_MODEL or claude-haiku-5-5)")
    ext.add_argument("--max-pages", type=int, default=4, help="Pages sent per API call")
    ext.add_argument("--force", action="store_true", help="Write the Xero CSV even if checks fail")

    args = parser.parse_args(argv)

    if args.command == "samples":
        from samples.generate_samples import generate_all

        for path in generate_all(ROOT / "samples"):
            print(f"created {path}")
        return 0

    if args.command == "demo":
        from samples.generate_samples import generate_all
        from .simulate import SimulatedExtractor

        pdf_dir = ROOT / "samples" / "pdfs"
        if not any(pdf_dir.glob("*.pdf")):
            generate_all(ROOT / "samples")
        print("OFFLINE DEMO - extraction is simulated from the answer key with deliberate mistakes.\n"
              "No AI call is made. Watch which mistakes the checks catch.\n")
        run(find_pdfs(pdf_dir), SimulatedExtractor(), args.out, max_pages=4, force=False)
        print(f"Open the .review.xlsx files in {args.out} to see what a reviewer would see.")
        return 0

    if args.command == "extract":
        from .llm import ClaudeExtractor, ExtractionError

        load_dotenv()
        try:
            extractor = ClaudeExtractor(model=args.model)
            return run(find_pdfs(args.target), extractor, args.out, args.max_pages, args.force)
        except ExtractionError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1
    return 1


if __name__ == "__main__":
    sys.exit(main())
