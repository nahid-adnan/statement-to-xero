"""Read the text layer of a PDF, page by page, and split it into LLM-sized chunks."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import pdfplumber

# Below this many non-space characters per page, the PDF is probably a scan
# (an image with no text layer) and needs OCR before it can be read.
MIN_CHARS_PER_PAGE = 40


@dataclass
class PageText:
    number: int  # 1-based
    text: str


def extract_pages(pdf_path: str | Path) -> list[PageText]:
    pages: list[PageText] = []
    with pdfplumber.open(str(pdf_path)) as pdf:
        for i, page in enumerate(pdf.pages, start=1):
            # layout=True keeps column spacing, which helps tell Debit from Credit.
            text = page.extract_text(layout=True) or ""
            # Trim trailing spaces on each line to keep prompts small.
            text = "\n".join(line.rstrip() for line in text.splitlines()).strip("\n")
            pages.append(PageText(number=i, text=text))
    return pages


def is_probably_scanned(pages: list[PageText]) -> bool:
    if not pages:
        return True
    chars = sum(len("".join(p.text.split())) for p in pages)
    return chars < MIN_CHARS_PER_PAGE * len(pages)


def chunk_pages(pages: list[PageText], max_pages: int = 4, max_chars: int = 15000) -> list[list[PageText]]:
    """Group consecutive pages so each LLM call stays small and focused."""
    chunks: list[list[PageText]] = []
    current: list[PageText] = []
    size = 0
    for page in pages:
        if current and (len(current) >= max_pages or size + len(page.text) > max_chars):
            chunks.append(current)
            current, size = [], 0
        current.append(page)
        size += len(page.text)
    if current:
        chunks.append(current)
    return chunks


def render_for_prompt(pages: list[PageText]) -> str:
    return "\n\n".join(f"=== PAGE {p.number} ===\n{p.text}" for p in pages)


def full_text(pages: list[PageText]) -> str:
    return "\n".join(p.text for p in pages)
