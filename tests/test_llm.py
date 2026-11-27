"""Tests for the Claude extractor that never touch the internet.

A fake HTTP server (httpx.MockTransport) stands in for the Anthropic API, so
the real SDK builds and sends real requests and parses real responses.
"""
import json

import anthropic
import pytest

try:  # newer SDKs ship their own HTTP library (httpx2); older ones use httpx
    import httpx2 as httpx
except ImportError:  # pragma: no cover
    import httpx

from stx.checks import run_checks
from stx.llm import STATEMENT_TOOL, ClaudeExtractor, ExtractionError
from stx.pdf_text import extract_pages, full_text


def tool_response(payload, stop_reason="tool_use"):
    return {
        "id": "msg_test",
        "type": "message",
        "role": "assistant",
        "model": "claude-haiku-5-5",
        "content": [{"type": "tool_use", "id": "toolu_test", "name": "record_statement", "input": payload}],
        "stop_reason": stop_reason,
        "stop_sequence": None,
        "usage": {"input_tokens": 1200, "output_tokens": 800},
    }


def make_extractor(handler, **kwargs):
    client = anthropic.Anthropic(
        api_key="test-key",
        base_url="https://api.test",
        max_retries=0,
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    return ClaudeExtractor(model="claude-haiku-5-5", client=client, sleep=lambda s: None, **kwargs)


def answer_key(samples_dir, stem):
    data = json.loads((samples_dir / "ground_truth" / f"{stem}.json").read_text())
    for t in data["transactions"]:  # the model returns JSON numbers, not strings
        t["amount"], t["balance"] = float(t["amount"]), float(t["balance"])
    data["opening_balance"] = float(data["opening_balance"])
    data["closing_balance"] = float(data["closing_balance"])
    return data


def test_request_shape_and_parsing(samples_dir):
    sent = []
    payload = answer_key(samples_dir, "coral_coast_2026-07")

    def handler(request):
        sent.append(json.loads(request.content))
        return httpx.Response(200, json=tool_response(payload))

    pdf = samples_dir / "pdfs" / "coral_coast_2026-07.pdf"
    pages = extract_pages(pdf)
    stmt = make_extractor(handler).extract(pages, pdf.name)

    body = sent[0]
    assert body["model"] == "claude-haiku-5-5"
    assert body["tool_choice"] == {"type": "tool", "name": STATEMENT_TOOL["name"]}
    assert "12,450.27" in body["messages"][0]["content"]  # the PDF text was sent
    assert len(stmt.transactions) == 18
    assert stmt.input_tokens == 1200 and stmt.output_tokens == 800
    assert run_checks(stmt, source_text=full_text(pages)) == []  # floats became exact Decimals


def test_multipage_is_split_and_merged(samples_dir):
    stem = "coral_coast_2026-09_multipage"
    full = answer_key(samples_dir, stem)
    calls = []

    def handler(request):
        calls.append(json.loads(request.content))
        n = len(calls)
        part = dict(full)
        half = len(full["transactions"]) // 2
        part["transactions"] = full["transactions"][:half] if n == 1 else full["transactions"][half:]
        if n == 1:
            part["closing_balance"] = None  # first chunk only sees "carried forward"
        else:
            part["opening_balance"] = 999.99  # must be ignored for later chunks
        return httpx.Response(200, json=tool_response(part))

    pdf = samples_dir / "pdfs" / f"{stem}.pdf"
    pages = extract_pages(pdf)
    stmt = make_extractor(handler).extract(pages, pdf.name, max_pages=2)
    assert len(calls) == 2
    assert "pages 1-2 of 3" in calls[0]["messages"][0]["content"]
    assert len(stmt.transactions) == len(full["transactions"])
    assert run_checks(stmt) == []


def test_rate_limit_is_retried_then_succeeds(samples_dir):
    payload = answer_key(samples_dir, "coral_coast_2026-07")
    attempts = {"n": 0}

    def handler(request):
        attempts["n"] += 1
        if attempts["n"] <= 2:
            return httpx.Response(429, headers={"retry-after": "0"},
                                  json={"type": "error", "error": {"type": "rate_limit_error", "message": "slow down"}})
        return httpx.Response(200, json=tool_response(payload))

    pdf = samples_dir / "pdfs" / "coral_coast_2026-07.pdf"
    stmt = make_extractor(handler).extract(extract_pages(pdf), pdf.name)
    assert attempts["n"] == 3
    assert len(stmt.transactions) == 18


def test_gives_up_after_max_retries(samples_dir):
    def handler(request):
        return httpx.Response(529, json={"type": "error", "error": {"type": "overloaded_error", "message": "busy"}})

    pdf = samples_dir / "pdfs" / "coral_coast_2026-07.pdf"
    with pytest.raises(ExtractionError, match="Gave up after 3 attempts"):
        make_extractor(handler, max_retries=2).extract(extract_pages(pdf), pdf.name)


def test_bad_api_key_gives_a_clear_message(samples_dir):
    def handler(request):
        return httpx.Response(401, json={"type": "error", "error": {"type": "authentication_error", "message": "bad key"}})

    pdf = samples_dir / "pdfs" / "coral_coast_2026-07.pdf"
    with pytest.raises(ExtractionError, match="API key was rejected"):
        make_extractor(handler).extract(extract_pages(pdf), pdf.name)


def test_truncated_response_is_not_silently_accepted(samples_dir):
    payload = answer_key(samples_dir, "coral_coast_2026-07")

    def handler(request):
        return httpx.Response(200, json=tool_response(payload, stop_reason="max_tokens"))

    pdf = samples_dir / "pdfs" / "coral_coast_2026-07.pdf"
    with pytest.raises(ExtractionError, match="cut off"):
        make_extractor(handler).extract(extract_pages(pdf), pdf.name)


def test_missing_key_message(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    with pytest.raises(ExtractionError, match="ANTHROPIC_API_KEY is not set"):
        ClaudeExtractor()
