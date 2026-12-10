from urllib.parse import parse_qs, urlparse

import pytest

from ctrader_auth import (
    CTraderAuthError,
    OAuthTokens,
    build_authorization_url,
    require_demo_account,
    select_demo_account,
)


def test_authorization_url_requests_trading_scope_and_registered_redirect():
    url = build_authorization_url("client-123", "https://example.com/callback")
    query = parse_qs(urlparse(url).query)
    assert query["client_id"] == ["client-123"]
    assert query["redirect_uri"] == ["https://example.com/callback"]
    assert query["scope"] == ["trading"]
    assert query["product"] == ["web"]


def test_authorization_url_rejects_unregistered_or_invalid_inputs():
    with pytest.raises(CTraderAuthError):
        build_authorization_url("", "https://example.com/callback")
    with pytest.raises(CTraderAuthError):
        build_authorization_url("client", "not-a-url")
    with pytest.raises(CTraderAuthError):
        build_authorization_url("client", "https://example.com/callback", scope="admin")


def test_demo_guard_accepts_only_explicit_demo_identity():
    require_demo_account(False)
    with pytest.raises(CTraderAuthError):
        require_demo_account(True)
    with pytest.raises(CTraderAuthError):
        require_demo_account(False, mode="LIVE")


def test_oauth_token_model_is_typed():
    tokens = OAuthTokens("access", "refresh", 2628000)
    assert tokens.access_token == "access"
    assert tokens.refresh_token == "refresh"


def test_refresh_uses_documented_post_method_and_rotates_tokens(monkeypatch):
    from urllib.parse import parse_qs, urlparse

    import ctrader_auth

    captured = {}

    class FakeResponse:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            return b'{"accessToken":"new-access","refreshToken":"new-refresh","expiresIn":2628000,"tokenType":"bearer","errorCode":null}'

    def fake_urlopen(request, timeout):
        captured["method"] = request.get_method()
        captured["query"] = parse_qs(urlparse(request.full_url).query)
        return FakeResponse()

    monkeypatch.setattr(ctrader_auth, "urlopen", fake_urlopen)
    tokens = ctrader_auth.refresh_access_token(
        client_id="client",
        client_secret="secret",
        refresh_token="old-refresh",
    )

    assert captured["method"] == "POST"
    assert captured["query"]["grant_type"] == ["refresh_token"]
    assert captured["query"]["refresh_token"] == ["old-refresh"]
    assert tokens.access_token == "new-access"
    assert tokens.refresh_token == "new-refresh"



def test_account_selection_requires_exact_account_and_explicit_demo_flag():
    accounts = [
        {"ctidTraderAccountId": 111, "isLive": False},
        {"ctidTraderAccountId": 222, "isLive": True},
    ]
    assert select_demo_account(accounts, 111) == 111
    with pytest.raises(CTraderAuthError, match="not confirmed DEMO"):
        select_demo_account(accounts, 222)
    with pytest.raises(CTraderAuthError, match="not found exactly once"):
        select_demo_account(accounts, 333)


def test_account_selection_rejects_missing_is_live_flag():
    with pytest.raises(CTraderAuthError, match="did not explicitly provide"):
        select_demo_account([{"ctidTraderAccountId": 111}], 111)


def test_account_selection_rejects_duplicate_account_ids():
    accounts = [
        {"ctidTraderAccountId": 111, "isLive": False},
        {"ctidTraderAccountId": 111, "isLive": False},
    ]
    with pytest.raises(CTraderAuthError, match="not found exactly once"):
        select_demo_account(accounts, 111)
