"""Xero client tests against a fake Xero server (no internet, no Xero account needed)."""
import json
import urllib.parse
from datetime import date
from decimal import Decimal

import pytest

from stx import xero_api as xa
from stx.models import Statement


class FakeResponse:
    def __init__(self, status=200, body=None, headers=None):
        self.status_code = status
        self._body = body if body is not None else {}
        self.headers = headers or {}
        self.text = json.dumps(self._body)

    def json(self):
        return self._body


class FakeSession:
    """Records every request and replays scripted responses in order."""

    def __init__(self, get_responses=(), post_responses=()):
        self.get_responses = list(get_responses)
        self.post_responses = list(post_responses)
        self.gets, self.posts = [], []

    def get(self, url, params=None, headers=None, timeout=None):
        self.gets.append({"url": url, "params": params, "headers": headers})
        return self.get_responses.pop(0)

    def post(self, url, data=None, timeout=None):
        self.posts.append({"url": url, "data": data})
        return self.post_responses.pop(0)


def client_with(tmp_path, session, expires_at=10_000, now=1_000):
    store = xa.TokenStore(path=tmp_path / "token.json",
                          data={"access_token": "A1", "refresh_token": "R1", "expires_at": expires_at})
    waits = []
    client = xa.XeroClient("CLIENT", store, session=session, sleep=waits.append, clock=lambda: now)
    return client, store, waits


def txn(i, total, type_="RECEIVE", day=3, account="090", status="AUTHORISED"):
    return {"BankTransactionID": f"id{i}", "Type": type_, "Status": status, "Total": total,
            "DateString": f"2026-07-{day:02d}T00:00:00", "Contact": {"Name": f"Contact {i}"},
            "BankAccount": {"AccountID": "acc-guid", "Code": account, "Name": "Business Cheque"}}


# --- OAuth 2.0 / PKCE ------------------------------------------------------------------------
def test_pkce_challenge_matches_rfc7636_example():
    # Appendix B of RFC 7636
    assert xa.pkce_challenge("dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk") == "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM"
    verifier, challenge = xa.make_pkce_pair()
    assert 43 <= len(verifier) <= 128 and xa.pkce_challenge(verifier) == challenge


def test_authorize_url_has_everything_xero_needs():
    url = xa.build_authorize_url("CLIENT", "http://localhost:8080/callback", xa.DEFAULT_SCOPES, "STATE", "CHAL")
    assert url.startswith("https://login.xero.com/identity/connect/authorize?")
    q = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
    assert q["response_type"] == ["code"] and q["client_id"] == ["CLIENT"]
    assert q["code_challenge"] == ["CHAL"] and q["code_challenge_method"] == ["S256"]
    assert q["state"] == ["STATE"]
    assert "offline_access" in q["scope"][0] and "accounting.banktransactions.read" in q["scope"][0]


def test_callback_rejects_wrong_state():
    assert xa.parse_callback("/callback?code=XYZ&state=S1", "S1") == "XYZ"
    with pytest.raises(xa.XeroError, match="State did not match"):
        xa.parse_callback("/callback?code=XYZ&state=EVIL", "S1")
    with pytest.raises(xa.XeroError, match="refused"):
        xa.parse_callback("/callback?error=access_denied&state=S1", "S1")


def test_code_exchange_uses_pkce_and_no_secret(tmp_path):
    session = FakeSession(post_responses=[FakeResponse(200, {"access_token": "A", "refresh_token": "R", "expires_in": 1800})])
    client, store, _ = client_with(tmp_path, session)
    client.exchange_code("CODE", "VERIFIER")
    form = session.posts[0]["data"]
    assert session.posts[0]["url"] == "https://identity.xero.com/connect/token"
    assert form["grant_type"] == "authorization_code" and form["code_verifier"] == "VERIFIER"
    assert "client_secret" not in form
    saved = json.loads((tmp_path / "token.json").read_text())
    assert saved["access_token"] == "A" and saved["expires_at"] == 1_000 + 1800


def test_expiring_token_is_refreshed_and_rotated_refresh_token_saved(tmp_path):
    session = FakeSession(
        post_responses=[FakeResponse(200, {"access_token": "A2", "refresh_token": "R2", "expires_in": 1800})],
        get_responses=[FakeResponse(200, [{"tenantId": "T1", "tenantName": "Demo Company (AU)"}])],
    )
    client, store, _ = client_with(tmp_path, session, expires_at=1_030)  # 30 s left
    orgs = client.connections()
    assert orgs[0]["tenantId"] == "T1"
    assert session.posts[0]["data"]["grant_type"] == "refresh_token"
    assert session.posts[0]["data"]["refresh_token"] == "R1"
    assert session.gets[0]["headers"]["Authorization"] == "Bearer A2"
    assert store.data["refresh_token"] == "R2"  # the new, rotated refresh token is kept


def test_401_triggers_one_refresh_then_retry(tmp_path):
    session = FakeSession(
        get_responses=[FakeResponse(401), FakeResponse(200, [])],
        post_responses=[FakeResponse(200, {"access_token": "A2", "refresh_token": "R2", "expires_in": 1800})],
    )
    client, _, _ = client_with(tmp_path, session)
    assert client.connections() == []
    assert len(session.gets) == 2 and session.gets[1]["headers"]["Authorization"] == "Bearer A2"


def test_not_signed_in_gives_clear_message(tmp_path):
    client = xa.XeroClient("CLIENT", xa.TokenStore(path=tmp_path / "none.json"), session=FakeSession())
    with pytest.raises(xa.XeroError, match="xero-login"):
        client.connections()


# --- pagination ---------------------------------------------------------------------------
def test_pagination_follows_page_count(tmp_path):
    pages = [
        FakeResponse(200, {"pagination": {"page": 1, "pageSize": 2, "pageCount": 3, "itemCount": 5},
                           "BankTransactions": [txn(1, 10), txn(2, 20)]}),
        FakeResponse(200, {"pagination": {"page": 2, "pageSize": 2, "pageCount": 3, "itemCount": 5},
                           "BankTransactions": [txn(3, 30), txn(4, 40)]}),
        FakeResponse(200, {"pagination": {"page": 3, "pageSize": 2, "pageCount": 3, "itemCount": 5},
                           "BankTransactions": [txn(5, 50)]}),
    ]
    session = FakeSession(get_responses=pages)
    client, _, _ = client_with(tmp_path, session)
    items = list(client.iter_bank_transactions("T1", date(2026, 7, 1), date(2026, 7, 31), page_size=2))
    assert [i["BankTransactionID"] for i in items] == ["id1", "id2", "id3", "id4", "id5"]
    assert [g["params"]["page"] for g in session.gets] == [1, 2, 3]
    first = session.gets[0]
    assert first["url"] == "https://api.xero.com/api.xro/2.0/BankTransactions"
    assert first["headers"]["xero-tenant-id"] == "T1"
    assert first["params"]["where"] == "Date >= DateTime(2026, 07, 01) AND Date <= DateTime(2026, 07, 31)"


def test_pagination_without_page_count_stops_on_short_page(tmp_path):
    session = FakeSession(get_responses=[
        FakeResponse(200, {"BankTransactions": [txn(1, 10), txn(2, 20)]}),
        FakeResponse(200, {"BankTransactions": [txn(3, 30)]}),
    ])
    client, _, _ = client_with(tmp_path, session)
    items = list(client.iter_bank_transactions("T1", date(2026, 7, 1), date(2026, 7, 31), page_size=2))
    assert len(items) == 3 and len(session.gets) == 2


# --- rate limits and errors ------------------------------------------------------------------
def test_429_waits_for_retry_after_then_succeeds(tmp_path):
    session = FakeSession(get_responses=[
        FakeResponse(429, headers={"Retry-After": "7", "X-Rate-Limit-Problem": "minute"}),
        FakeResponse(200, [], headers={"X-MinLimit-Remaining": "40", "X-DayLimit-Remaining": "4900"}),
    ])
    client, _, waits = client_with(tmp_path, session)
    client.connections()
    assert waits == [7.0]
    assert client.limits["X-DayLimit-Remaining"] == "4900"


def test_slows_down_when_minute_allowance_nearly_used(tmp_path):
    session = FakeSession(get_responses=[FakeResponse(200, [], headers={"X-MinLimit-Remaining": "1"})])
    client, _, waits = client_with(tmp_path, session)
    client.connections()
    assert waits == [5]


def test_gives_up_after_repeated_429(tmp_path):
    session = FakeSession(get_responses=[FakeResponse(429, headers={"Retry-After": "1"})] * 3)
    client, _, waits = client_with(tmp_path, session)
    client.max_retries = 2
    with pytest.raises(xa.XeroError, match="kept failing after 3 attempts"):
        client.connections()
    assert waits == [1.0, 1.0]


def test_other_errors_are_not_retried(tmp_path):
    session = FakeSession(get_responses=[FakeResponse(403, {"Title": "Forbidden"})])
    client, _, _ = client_with(tmp_path, session)
    with pytest.raises(xa.XeroError, match="403"):
        client.connections()
    assert len(session.gets) == 1


# --- converting and comparing ------------------------------------------------------------------
def test_conversion_signs_filters_and_skips_deleted():
    items = [txn(1, 100, "RECEIVE"), txn(2, 40, "SPEND"), txn(3, 5, "SPEND", status="DELETED"),
             txn(4, 9, "RECEIVE", account="999")]
    out = xa.to_transactions(items, account="090")
    assert [t.amount for t in out] == [Decimal("100.00"), Decimal("-40.00")]
    assert out[0].date == date(2026, 7, 3) and out[0].description == "Contact 1"


def test_compare_finds_missing_and_extra_lines_with_date_tolerance(samples_dir):
    stmt = Statement.from_dict(json.loads((samples_dir / "ground_truth" / "coral_coast_2026-07.json").read_text()))
    in_xero = [t for t in stmt.transactions]
    missing_line = in_xero.pop(4)  # one statement line never made it into Xero
    shifted = in_xero[0]
    in_xero[0] = type(shifted)(date=shifted.date.replace(day=min(shifted.date.day + 2, 31)),
                               description="posted 2 days later", amount=shifted.amount)
    extra = type(shifted)(date=date(2026, 7, 15), description="duplicate entry", amount=Decimal("-12.34"))
    in_xero.append(extra)
    result = xa.compare(stmt, in_xero)
    assert result.missing_in_xero == [missing_line]
    assert result.only_in_xero == [extra]
    assert len(result.matched) == len(stmt.transactions) - 1
    assert not result.ok
    assert "MISSING IN XERO" in xa.summarise(result)


def test_browser_login_end_to_end_on_localhost(tmp_path):
    """Simulates the user approving access: the 'browser' follows Xero's redirect back to our local server."""
    import socket
    import threading
    import urllib.request

    with socket.socket() as sock:
        sock.bind(("localhost", 0))
        port = sock.getsockname()[1]
    redirect = f"http://localhost:{port}/callback"

    def fake_browser(url):
        query = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
        assert query["redirect_uri"] == [redirect]
        back = f"{redirect}?code=THE-CODE&state={query['state'][0]}"
        threading.Thread(target=lambda: urllib.request.urlopen(back, timeout=5).read(), daemon=True).start()

    session = FakeSession(post_responses=[FakeResponse(200, {"access_token": "A", "refresh_token": "R", "expires_in": 1800})])
    store = xa.TokenStore(path=tmp_path / "token.json")
    xa.login("CLIENT", redirect, tokens=store, session=session, open_browser=fake_browser)
    assert session.posts[0]["data"]["code"] == "THE-CODE"
    assert store.data["refresh_token"] == "R"
