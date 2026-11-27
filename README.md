# statement-to-xero

**Turns PDF bank statements into a checked, Xero-ready CSV, and refuses to hand over numbers that don't add up.**

![tests](https://github.com/nahid-adnan/statement-to-xero/actions/workflows/tests.yml/badge.svg)

## In plain English

Accounting firms still receive bank statements as PDFs: clients without bank feeds, closed accounts,
catch-up bookkeeping, year-end tax work. Someone copies every line into a spreadsheet by hand, then into Xero.

This tool reads the PDF, uses Claude (an AI model) to pull out each transaction, and then **checks the AI's
work the same way an accountant would**: every running balance and the closing balance must add up to the cent.
If anything is off, it points to the exact line and says what probably went wrong. A person reviews the
result in Excel and signs off. Only then is the CSV imported into Xero.

The AI does the typing. Arithmetic does the checking. A human makes the final call.

## How it works

```
 PDF statement
     │  pdfplumber reads the text layer (scans are detected and sent back for OCR)
     ▼
 Claude API  ── forced tool call returns JSON that matches a schema
     │          (long statements are split into page chunks and merged)
     ▼
 Checks (plain Python, no AI)
     • opening + all transactions = closing balance (to the cent)
     • every printed running balance matches the line before it
     • wrong-sign detection (money in vs money out)
     • every amount must literally appear in the PDF text (catches invented numbers)
     • dates inside the statement period / in order, duplicates, missing values
     ▼
 Outputs
     • <name>.review.xlsx  : flagged rows highlighted, live "Difference must be 0.00" formula,
                             reviewer and "Approved?" columns, and monthly money-in / money-out
                             totals (useful in due diligence, e.g. checking a seller's reported
                             turnover against what actually went through the bank)
     • <name>.xero.csv     : Date (DD/MM/YYYY), signed Amount, Description, Reference.
                             Only written when every check passes
     • <name>.extracted.json : audit trail of exactly what was extracted and flagged
```

## Try it in 2 minutes (no API key needed)

```bash
git clone https://github.com/nahid-adnan/statement-to-xero.git
cd statement-to-xero
python -m venv .venv
.venv\Scripts\activate          # Windows   (macOS/Linux: source .venv/bin/activate)
pip install -r requirements.txt

python -m stx demo              # offline demo with deliberately injected mistakes
python -m pytest -q             # 39 tests, no internet needed
```

The demo uses three **fictional** statements in two different bank layouts (`samples/pdfs`). It replays the
correct answers with typical AI mistakes injected (a flipped sign, a skipped line, a 3 misread as an 8) so you can
watch the checks catch each one. No AI call is made in demo mode. Example output:

```
coral_coast_2026-07.pdf             READY FOR REVIEW     18       0         0
coral_coast_2026-09_multipage.pdf   NEEDS ATTENTION      69       3         1
    ERROR   BALANCE_MISMATCH   row 36: ... a line worth -433.04 is missing just above it.
    ERROR   BALANCE_MISMATCH   row 66: ... (out by 500.00) ...
    WARNING AMOUNT_NOT_IN_SOURCE row 66: 2,889.90 does not appear anywhere in the PDF text.
tableland_cu_2026-08.pdf            NEEDS ATTENTION      20       2         0
    ERROR   SIGN_REVERSED      row 5: Amount 65.00 looks like it has the wrong sign ...
```

## Run it with Claude

```bash
copy .env.example .env          # then put your Anthropic API key in .env (never commit it)
python -m stx extract samples/pdfs
python -m stx extract "path\to\statement.pdf" --model claude-sonnet-5-5
```

Default model is `claude-haiku-5-5` (cheapest); change it with `--model` or `STX_MODEL` in `.env`.

## Check against Xero (OAuth 2.0, pagination, rate limits)

After a statement is imported, `xero-compare` answers the question an accountant actually asks:
**does Xero now hold exactly what the bank statement says?** It reads the account's bank transactions from the
Xero Accounting API and matches them to the statement line by line (exact amount, date within 3 days).

```bash
python -m stx xero-login                                   # opens Xero in your browser, lists organisations
python -m stx xero-compare output/coral_coast_2026-07.extracted.json --tenant-id <id> --account 090
```

Example, using the July sample statement and simulated Xero data with one line left out:

```
Matched: 17   Missing in Xero: 1   Only in Xero: 0
  MISSING IN XERO  03/07/2026     -1,053.72  ATO BPAY 551000123
  Net value of statement lines not yet in Xero: -1,053.72
```

How the Xero connection is built (`stx/xero_api.py`):

| Requirement | How it's handled |
|---|---|
| OAuth 2.0 | Authorisation code flow **with PKCE**, which Xero recommends for apps that can't keep a secret. No client secret exists to leak. `state` is checked to block forged redirects. |
| Tokens | Access tokens last 30 minutes and are refreshed automatically a minute early. Xero rotates refresh tokens, so the new one is always saved. Tokens live in your home folder, not the project. |
| Least privilege | Asks only for `accounting.banktransactions.read` (read-only), plus `offline_access` for refresh. |
| Pagination | Follows Xero's `pagination.pageCount`, falling back to "stop at a short page" if it's absent. |
| Rate limits | On HTTP 429 waits the server's `Retry-After` seconds; reads `X-MinLimit-Remaining` and eases off near Xero's 60-calls-a-minute limit; retries 5xx with backoff; refreshes once on 401. |
| Errors | Anything else (e.g. 403) fails fast with a clear message instead of retrying blindly. |

To try it for free with Xero's Demo Company: create an app at developer.xero.com (choose **Auth code with PKCE**,
redirect URI `http://localhost:8080/callback`), put its client ID in `.env` as `XERO_CLIENT_ID`, then run `xero-login`.
The Xero code is tested against a fake Xero server (`tests/test_xero_api.py`), including the browser sign-in
round trip on localhost.

## Measuring accuracy

`python eval/evaluate.py` runs the real extractor on the samples and scores it against the answer key
(`samples/ground_truth`): transactions found (recall), transactions invented (precision), dates right,
amounts exact to the cent, opening/closing balances, and how many check errors were raised.
Reports are saved in `eval/results/`.

<!-- Paste the latest results table here after running eval/evaluate.py -->

## Design decisions

| Decision | Why |
|---|---|
| Forced tool call with a JSON schema | Structured output instead of parsing free text |
| `Decimal`, never `float`, for money | Balances must tie out to the cent |
| Model told to return `null` when unsure | A blank is fixed in minutes; a wrong number can reach a tax return |
| Checks are plain Python, not another AI call | Deterministic, explainable, free to run |
| CSV withheld when checks fail | Bad numbers can't reach Xero by accident (`--force` exists for reviewers) |
| Own retry loop with backoff + `retry-after` | Handles rate limits (429) and overloads without hammering the API |
| Account numbers masked to last 4 digits in outputs | Data minimisation |
| Xero access is read-only and uses PKCE | Least privilege; no client secret to manage |
| Fictional sample data only | Safe to publish; no client data in this repo |

## Security and privacy

- The API key lives in `.env`, which is git-ignored. Nothing secret is in the code.
- `.gitignore` also excludes `output/` and a `private/` folder for real statements.
- Statement text is sent to the Anthropic API for extraction. Real client data should only be processed under the
  firm's confidentiality and data-handling policies, ideally on test or de-identified data first.

## Limitations (honest list)

- Scanned PDFs (images) are detected and skipped. OCR is not built in yet.
- Tested on synthetic statements in two layouts, not on every Australian bank's format.
- The checks prove the numbers are *consistent*, not that every description is perfect. That's why a human reviews.
- Importing into Xero stays a human step (CSV via Bank account → Import a Statement). The API is only used to *read*
  and check, so nothing reaches the ledger without a person.
- The Xero connection has been tested against a fake Xero server; run it against Xero's Demo Company to see it live.

## Next steps

1. **Same pattern for financial statements.** Pull a business's P&L and balance sheet from PDF into a
   valuation or benchmarking template, with checks that financial statements give for free: lines add up
   to subtotals, the balance sheet balances, and each year's comparative column matches the prior year.
   Suggested owner-earnings add-backs are flagged for the valuer to decide, never applied automatically.
2. OCR for scanned statements (e.g. Tesseract or Azure Document Intelligence)
3. Pick up new PDFs from a OneDrive folder via the Microsoft Graph API
4. Wrap the extractor as an MCP tool so an agent can call it inside a larger workflow

## Project layout

```
stx/            the package: pdf_text, llm, checks, export, pipeline, cli, simulate, xero_api
samples/        generator for fictional statements + answer keys
eval/           accuracy evaluation against the answer keys
tests/          pytest suite (fake API server, no network)
```

## About

Author: **B M Nahid Hasan Adnan**, Master of Data Science student, James Cook University (Cairns).
License: MIT.
