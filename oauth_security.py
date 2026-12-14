"""Security primitives for the cTrader OAuth redirect flow.

The caller must keep the expected state in server-side session storage and
consume it once. Never put client secrets or OAuth tokens in browser output.
"""
from __future__ import annotations

import hmac
import secrets
from urllib.parse import urlparse

from ctrader_auth import CTraderAuthError


def generate_oauth_state() -> str:
    """Return a cryptographically random OAuth CSRF state value."""
    return secrets.token_urlsafe(32)


def validate_oauth_state(expected_state: str, received_state: str) -> None:
    """Fail closed when the callback state is absent or does not match."""
    if (
        not isinstance(expected_state, str)
        or not isinstance(received_state, str)
        or not expected_state
        or not received_state
        or not hmac.compare_digest(expected_state, received_state)
    ):
        raise CTraderAuthError("OAuth state validation failed; refusing callback.")


def validate_redirect_uri(redirect_uri: str) -> str:
    """Allow HTTPS publicly; allow plain HTTP only for local development."""
    if not isinstance(redirect_uri, str) or not redirect_uri:
        raise CTraderAuthError("A registered redirect URI is required.")
    parsed = urlparse(redirect_uri)
    loopback = parsed.hostname in {"localhost", "127.0.0.1", "::1"}
    secure_scheme = parsed.scheme == "https" or (
        parsed.scheme == "http" and loopback
    )
    if (
        not secure_scheme
        or not parsed.netloc
        or parsed.username
        or parsed.password
        or parsed.fragment
    ):
        raise CTraderAuthError(
            "Redirect URI must use HTTPS (HTTP only for localhost), "
            "with no embedded credentials or fragment."
        )
    return redirect_uri
