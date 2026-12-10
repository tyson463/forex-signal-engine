from urllib.parse import parse_qs, urlparse

import pytest

from ctrader_auth import (
    CTraderAuthError,
    OAuthTokens,
    build_authorization_url,
    require_demo_account,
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
