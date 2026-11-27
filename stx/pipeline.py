"""Glue: PDF -> text -> extraction -> checks -> outputs."""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from .checks import ERROR, READY, Issue, run_checks, status_for
from .export import write_review_workbook, write_xero_csv
from .models import Statement
from .pdf_text import PageText, extract_pages, full_text, is_probably_scanned


class Extractor(Protocol):
    name: str

    def extract(self, pages: list[PageText], source_file: str, max_pages: int = 4) -> Statement: ...


@dataclass
class Result:
    pdf: Path
    status: str
    statement: Statement | None = None
    issues: list[Issue] = field(default_factory=list)
    outputs: dict[str, Path] = field(default_factory=dict)

    @property
    def errors(self) -> int:
        return sum(i.severity == ERROR for i in self.issues)

    @property
    def warnings(self) -> int:
        return sum(i.severity != ERROR for i in self.issues)


def process_pdf(pdf: Path, extractor: Extractor, out_dir: Path, max_pages: int = 4, force: bool = False) -> Result:
    pdf = Path(pdf)
    out_dir = Path(out_dir)
    pages = extract_pages(pdf)
    if is_probably_scanned(pages):
        return Result(pdf, "SKIPPED", issues=[Issue(ERROR, "NO_TEXT_LAYER",
            "This PDF has no readable text (probably a scan). It needs OCR first.")])

    statement = extractor.extract(pages, source_file=pdf.name, max_pages=max_pages)
    issues = run_checks(statement, source_text=full_text(pages))
    status = status_for(issues)
    result = Result(pdf, status, statement, issues)

    out_dir.mkdir(parents=True, exist_ok=True)
    stem = pdf.stem
    # Audit trail: exactly what was extracted and what the checks said.
    audit = {"status": status, "statement": statement.to_dict(), "issues": [i.to_dict() for i in issues]}
    audit_path = out_dir / f"{stem}.extracted.json"
    audit_path.write_text(json.dumps(audit, indent=2), encoding="utf-8")
    result.outputs["audit"] = audit_path
    result.outputs["review"] = write_review_workbook(statement, issues, status, out_dir / f"{stem}.review.xlsx")
    # The Xero file is only produced when the numbers reconcile (or the user forces it).
    if status == READY or force:
        result.outputs["xero_csv"] = write_xero_csv(statement, out_dir / f"{stem}.xero.csv")
    return result


def find_pdfs(target: Path) -> list[Path]:
    target = Path(target)
    if target.is_file():
        return [target]
    return sorted(p for p in target.glob("*.pdf"))
