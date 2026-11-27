"""Read bank transactions from Xero and check them against a PDF statement.

Why: after a statement is imported, an accountant wants to know "does Xero now hold
exactly what the bank statement says?". This module answers that by reading the
account's transactions from the Xero Accounting API and matching them line by line.

What it demonstrates:
* OAuth 2.0 with PKCE: the flow Xero recommends for apps that can't keep a secret.
  No client secret is stored. Access tokens last 30 minutes and are refreshed
  automatically; Xero rotates the refresh token, so the new one is always saved.
* Least privilege: by default it asks only for read access to bank transactions.
* Pagination: results arrive in pages; it keeps fetching until the last page.
* Rate limits: on HTTP 429 it waits for the server's Retry-After seconds, and it
  slows down when the per-minute allowance is nearly used up.

Endpoints, parameters and field names follow Xero's published OpenAPI spec
(github.com/XeroAPI/Xero-OpenAPI) and developer documentation.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
import time
import urllib.parse
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable, Iterator

from .models import Statement, Transaction, money_str, to_money

AUTHORIZE_URL = "https://login.xero.com/identity/connect/authorize"
TOKEN_URL = "https://identity.xero.com/connect/token"
CONNECTIONS_URL = "https://api.xero.com/connections"
API_BASE = "https://api.xero.com/api.xro/2.0"
# Apps created on or after 2 March 2026 use Xero's granular scopes. For an older app,
# set XERO_SCOPES to use accounting.transactions.read instead.
DEFAULT_SCOPES = "openid profile email offline_access accounting.banktransactions.read"
DEFAULT_REDIRECT_URI = "http://localhost:8080/callback"
DEFAULT_TOKEN_FILE = Path.home() / ".statement-to-xero" / "xero_token.json"


class XeroError(RuntimeError):
    """A Xero call failed in a way that retrying won't fix."""


# ----------------------------------------------------------------------------- OAuth 2.0 + PKCE
def make_pkce_pair() -> tuple[str, str]:
    """Return (code_verifier, code_challenge) as defined in RFC 7636 (S256 method)."""
    verifier = secrets.token_urlsafe(64)[:96]  # 43-128 characters allowed
    return verifier, pkce_challenge(verifier)


def pkce_challenge(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def build_authorize_url(client_id: str, redirect_uri: str, scopes: str, state: str, code_challenge: str) -> str:
    query = {
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "scope": scopes,
        "state": state,
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
    }
    return f"{AUTHORIZE_URL}?{urllib.parse.urlencode(query, quote_via=urllib.parse.quote)}"


def parse_callback(path: str, expected_state: str) -> str:
    """Pull the authorisation code out of the redirect URL, refusing a mismatched state (CSRF guard)."""
    params = urllib.parse.parse_qs(urllib.parse.urlparse(path).query)
    if "error" in params:
        raise XeroError(f"Xero refused the sign-in: {params['error'][0]}")
    if params.get("state", [None])[0] != expected_state:
        raise XeroError("State did not match. The sign-in was not started by this app, so it was rejected.")
    code = params.get("code", [None])[0]
    if not code:
        raise XeroError("No authorisation code in the redirect.")
    return code


@dataclass
class TokenStore:
    """Keeps tokens in a file in your home folder (never in the project, never on GitHub)."""

    path: Path = DEFAULT_TOKEN_FILE
    data: dict[str, Any] = field(default_factory=dict)

    def load(self) -> "TokenStore":
        if self.path.exists():
            self.data = json.loads(self.path.read_text(encoding="utf-8"))
        return self

    def save(self, tokens: dict[str, Any], now: float) -> None:
        self.data = {
            "access_token": tokens["access_token"],
            "refresh_token": tokens.get("refresh_token", self.data.get("refresh_token")),
            "expires_at": now + int(tokens.get("expires_in", 1800)),
        }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.data), encoding="utf-8")
        try:
            os.chmod(self.path, 0o600)  # owner-only where the OS supports it
        except OSError:
            pass


# ----------------------------------------------------------------------------- API client
class XeroClient:
    def __init__(
        self,
        client_id: str,
        tokens: TokenStore,
        session: Any = None,
        redirect_uri: str = DEFAULT_REDIRECT_URI,
        max_retries: int = 4,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.time,
    ) -> None:
        if session is None:
            import requests

            session = requests.Session()
        self.client_id = client_id
        self.tokens = tokens
        self.session = session
        self.redirect_uri = redirect_uri
        self.max_retries = max_retries
        self._sleep = sleep
        self._clock = clock
        self.calls = 0
        self.limits: dict[str, str] = {}

    # --- tokens
    def exchange_code(self, code: str, code_verifier: str) -> None:
        self._token_request({
            "grant_type": "authorization_code",
            "client_id": self.client_id,
            "code": code,
            "redirect_uri": self.redirect_uri,
            "code_verifier": code_verifier,
        })

    def refresh(self) -> None:
        refresh_token = self.tokens.data.get("refresh_token")
        if not refresh_token:
            raise XeroError("No refresh token saved. Run: python -m stx xero-login")
        self._token_request({
            "grant_type": "refresh_token",
            "client_id": self.client_id,
            "refresh_token": refresh_token,
        })

    def _token_request(self, form: dict[str, str]) -> None:
        response = self.session.post(TOKEN_URL, data=form, timeout=30)
        if response.status_code != 200:
            raise XeroError(f"Token request failed ({response.status_code}). Sign in again with: python -m stx xero-login")
        self.tokens.save(response.json(), now=self._clock())

    def access_token(self) -> str:
        if not self.tokens.data.get("access_token"):
            raise XeroError("Not signed in to Xero. Run: python -m stx xero-login")
        if self.tokens.data.get("expires_at", 0) - self._clock() < 60:  # refresh a minute early
            self.refresh()
        return self.tokens.data["access_token"]

    # --- one HTTP GET with retries
    def get(self, url: str, params: dict[str, Any] | None = None, tenant_id: str | None = None) -> Any:
        refreshed = False
        for attempt in range(self.max_retries + 1):
            headers = {"Authorization": f"Bearer {self.access_token()}", "Accept": "application/json"}
            if tenant_id:
                headers["xero-tenant-id"] = tenant_id
            response = self.session.get(url, params=params, headers=headers, timeout=60)
            self.calls += 1
            self._note_limits(response.headers)

            if response.status_code == 200:
                return response.json()
            if response.status_code == 401 and not refreshed:  # token died early: refresh once
                self.refresh()
                refreshed = True
                continue
            if response.status_code == 429 or response.status_code >= 500:
                if attempt == self.max_retries:
                    break
                wait = _retry_after(response.headers) if response.status_code == 429 else None
                wait = wait if wait is not None else min(60.0, 2.0 ** attempt)
                problem = response.headers.get("X-Rate-Limit-Problem", "")
                print(f"  ! Xero {response.status_code}{' (' + problem + ' limit)' if problem else ''}; waiting {wait:.0f}s")
                self._sleep(wait)
                continue
            raise XeroError(f"Xero returned {response.status_code}: {response.text[:300]}")
        raise XeroError(f"Xero kept failing after {self.max_retries + 1} attempts ({response.status_code}).")

    def _note_limits(self, headers: Any) -> None:
        for name in ("X-MinLimit-Remaining", "X-DayLimit-Remaining", "X-AppMinLimit-Remaining"):
            if headers.get(name) is not None:
                self.limits[name] = headers.get(name)
        minute_left = self.limits.get("X-MinLimit-Remaining")
        if minute_left is not None and minute_left.isdigit() and int(minute_left) <= 2:
            self._sleep(5)  # nearly at 60 calls/minute for this organisation: ease off

    # --- endpoints
    def connections(self) -> list[dict[str, Any]]:
        """The Xero organisations (tenants) this sign-in can read."""
        return self.get(CONNECTIONS_URL)

    def iter_bank_transactions(self, tenant_id: str, date_from: date, date_to: date, page_size: int = 100) -> Iterator[dict]:
        """Yield every bank transaction dated within the range, one page at a time."""
        where = (f"Date >= DateTime({date_from.year}, {date_from.month:02d}, {date_from.day:02d}) AND "
                 f"Date <= DateTime({date_to.year}, {date_to.month:02d}, {date_to.day:02d})")
        page = 1
        while True:
            body = self.get(f"{API_BASE}/BankTransactions", tenant_id=tenant_id,
                            params={"where": where, "order": "Date ASC", "page": page, "pageSize": page_size})
            items = body.get("BankTransactions", []) or []
            yield from items
            info = body.get("pagination") or {}
            page_count = info.get("pageCount")
            if page_count is not None:
                if page >= int(page_count):
                    return
            elif len(items) < page_size:  # no pagination block: a short page means the end
                return
            page += 1


def _retry_after(headers: Any) -> float | None:
    value = headers.get("Retry-After")
    try:
        return float(value) if value is not None else None
    except ValueError:
        return None


# ----------------------------------------------------------------------------- converting and comparing
SKIP_STATUSES = {"DELETED", "VOIDED"}


def to_transactions(items: list[dict], account: str | None = None) -> list[Transaction]:
    """Convert Xero BankTransactions to our model. `account` matches AccountID, Code or Name."""
    out = []
    for item in items:
        if item.get("Status") in SKIP_STATUSES:
            continue
        bank = item.get("BankAccount") or {}
        if account and account.lower() not in {str(bank.get(k, "")).lower() for k in ("AccountID", "Code", "Name")}:
            continue
        total = to_money(item.get("Total"))
        if total is not None and str(item.get("Type", "")).startswith("SPEND"):
            total = -abs(total)
        description = (item.get("Contact") or {}).get("Name") or item.get("Reference") or item.get("Type", "")
        out.append(Transaction(
            date=date.fromisoformat(str(item.get("DateString", ""))[:10]) if item.get("DateString") else None,
            description=str(description),
            amount=total,
            reference=item.get("Reference"),
        ))
    return out


@dataclass
class Comparison:
    matched: list[tuple[Transaction, Transaction]]
    missing_in_xero: list[Transaction]
    only_in_xero: list[Transaction]

    @property
    def ok(self) -> bool:
        return not self.missing_in_xero and not self.only_in_xero


def compare(statement: Statement, xero: list[Transaction], day_tolerance: int = 3) -> Comparison:
    """Match on exact amount, then the nearest date within `day_tolerance` days.

    Bank and ledger dates can differ by a day or two, so an exact-date match is too strict;
    the amount must still match to the cent.
    """
    remaining = list(xero)
    matched, missing = [], []
    for line in statement.transactions:
        candidates = [x for x in remaining if x.amount == line.amount and x.date and line.date
                      and abs((x.date - line.date).days) <= day_tolerance]
        if not candidates:
            missing.append(line)
            continue
        best = min(candidates, key=lambda x: abs((x.date - line.date).days))
        remaining.remove(best)
        matched.append((line, best))
    return Comparison(matched, missing, remaining)


def write_comparison_csv(result: Comparison, path: Path) -> Path:
    import csv

    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["Result", "Statement date", "Statement description", "Amount", "Xero date", "Xero description"])
        for line, x in result.matched:
            writer.writerow(["MATCHED", line.date, line.description, line.amount, x.date, x.description])
        for line in result.missing_in_xero:
            writer.writerow(["MISSING IN XERO", line.date, line.description, line.amount, "", ""])
        for x in result.only_in_xero:
            writer.writerow(["ONLY IN XERO", "", "", x.amount, x.date, x.description])
    return path


# ----------------------------------------------------------------------------- interactive sign-in
def login(client_id: str, redirect_uri: str = DEFAULT_REDIRECT_URI, scopes: str = DEFAULT_SCOPES,
          tokens: TokenStore | None = None, session: Any = None,
          open_browser: Callable[[str], Any] | None = None) -> XeroClient:
    """Open the browser, let the user approve access, catch the redirect on localhost, save tokens."""
    import webbrowser
    from http.server import BaseHTTPRequestHandler, HTTPServer

    tokens = tokens or TokenStore()
    verifier, challenge = make_pkce_pair()
    state = secrets.token_urlsafe(24)
    url = build_authorize_url(client_id, redirect_uri, scopes, state, challenge)
    target = urllib.parse.urlparse(redirect_uri)
    captured: dict[str, str] = {}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 (name required by http.server)
            captured["path"] = self.path
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(b"<h2>Signed in. You can close this tab and return to the terminal.</h2>")

        def log_message(self, *args):  # keep the terminal quiet
            pass

    server = HTTPServer((target.hostname or "localhost", target.port or 80), Handler)
    print("Opening Xero in your browser. If it doesn't open, paste this link into it:\n" + url)
    (open_browser or webbrowser.open)(url)
    while "path" not in captured:
        server.handle_request()
    server.server_close()

    client = XeroClient(client_id, tokens, session=session, redirect_uri=redirect_uri)
    client.exchange_code(parse_callback(captured["path"], state), verifier)
    return client


def summarise(result: Comparison) -> str:
    total_missing = sum((t.amount for t in result.missing_in_xero if t.amount is not None), Decimal("0"))
    lines = [f"Matched: {len(result.matched)}   Missing in Xero: {len(result.missing_in_xero)}   "
             f"Only in Xero: {len(result.only_in_xero)}"]
    for t in result.missing_in_xero:
        lines.append(f"  MISSING IN XERO  {t.date:%d/%m/%Y}  {money_str(t.amount):>12}  {t.description}")
    for t in result.only_in_xero:
        lines.append(f"  ONLY IN XERO     {t.date:%d/%m/%Y}  {money_str(t.amount):>12}  {t.description}")
    if result.missing_in_xero:
        lines.append(f"  Net value of statement lines not yet in Xero: {money_str(total_missing)}")
    return "\n".join(lines)


def statement_from_audit(path: Path) -> Statement:
    """Load the <name>.extracted.json audit file written by `python -m stx extract`."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    return Statement.from_dict(data["statement"], source_file=data["statement"].get("source_file", ""))


def date_range_for(statement: Statement) -> tuple[date, date]:
    dates = [t.date for t in statement.transactions if t.date]
    start = statement.period_start or (min(dates) if dates else date.today())
    end = statement.period_end or (max(dates) if dates else date.today())
    # widen by a few days so lines posted slightly later in Xero are still found
    return start - timedelta(days=3), end + timedelta(days=3)

