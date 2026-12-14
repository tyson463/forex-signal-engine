import pytest

from ctrader_auth import CTraderAuthError
from oauth_security import (
    generate_oauth_state,
    validate_oauth_state,
    validate_redirect_uri,
)


def test_oauth_state_is_random_and_matches():
    first = generate_oauth_state()
    second = generate_oauth_state()
    assert len(first) >= 32
    assert first != second
    validate_oauth_state(first, first)


def test_oauth_state_mismatch_or_missing_value_fails_closed():
    with pytest.raises(CTraderAuthError, match="state validation failed"):
        validate_oauth_state(generate_oauth_state(), generate_oauth_state())
    with pytest.raises(CTraderAuthError):
        validate_oauth_state("expected", "")


def test_redirect_uri_requires_https_outside_localhost():
    assert validate_redirect_uri("https://example.com/oauth/callback")
    assert validate_redirect_uri("http://localhost:8000/oauth/callback")
    with pytest.raises(CTraderAuthError):
        validate_redirect_uri("http://example.com/oauth/callback")
    with pytest.raises(CTraderAuthError):
        validate_redirect_uri("https://user:pass@example.com/callback")
    with pytest.raises(CTraderAuthError):
        validate_redirect_uri("https://example.com/callback#fragment")
