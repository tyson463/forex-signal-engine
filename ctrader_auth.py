"""cTrader Open API OAuth helpers.

Secrets and tokens are supplied at runtime; this module never persists them.
The trading integration is deliberately DEMO-only.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlparse
from urllib.request import Request, urlopen

AUTHORIZE_URL = "https://id.ctrader.com/my/settings/openapi/grantingaccess/"
TOKEN_URL = "https://openapi.ctrader.com/apps/token"
DEMO_HOST = "demo.ctraderapi.com"
PROTOBUF_PORT = 5035
DEMO_MODE = "DEMO"


class CTraderAuthError(RuntimeError):
    """Raised when cTrader OAuth configuration or exchange fails."""


@dataclass(frozen=True)
class OAuthTokens:
    access_token: str
    refresh_token: str
    expires_in: int
    token_type: str = "Bearer"


def build_authorization_url(client_id: str, redirect_uri: str, *, scope: str = "trading") -> str:
    """Build the account-consent URL; redirect URI must be registered in the portal."""
    if not client_id or not redirect_uri:
        raise CTraderAuthError("Client ID and registered redirect URI are required.")
    parsed = urlparse(redirect_uri)
    if parsed.scheme not in {"https", "http"} or not parsed.netloc:
        raise CTraderAuthError("Redirect URI must be an absolute HTTP(S) URL.")
    if scope not in {"accounts", "trading"}:
        raise CTraderAuthError("Scope must be 'accounts' or 'trading'.")
    query = urlencode({
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "scope": scope,
        "product": "web",
    })
    return f"{AUTHORIZE_URL}?{query}"


def _request_token(params: dict, *, method: str = "GET", timeout: float = 15.0) -> OAuthTokens:
    request = Request(
        f"{TOKEN_URL}?{urlencode(params)}",
        headers={"Accept": "application/json"},
        method=method,
    )
    try:
        with urlopen(request, timeout=timeout) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except (HTTPError, URLError, TimeoutError, ValueError) as exc:
        raise CTraderAuthError("cTrader token request failed.") from exc

    if payload.get("errorCode") or not payload.get("accessToken") or not payload.get("refreshToken"):
        raise CTraderAuthError(payload.get("description") or payload.get("errorCode") or "Invalid token response.")
    expires_in = payload.get("expiresIn")
    if not isinstance(expires_in, int) or expires_in <= 0:
        raise CTraderAuthError("cTrader returned an invalid token expiry.")
    return OAuthTokens(
        access_token=payload["accessToken"],
        refresh_token=payload["refreshToken"],
        expires_in=expires_in,
        token_type=payload.get("tokenType", "Bearer"),
    )


def exchange_authorization_code(
    *, client_id: str, client_secret: str, code: str, redirect_uri: str
) -> OAuthTokens:
    """Exchange the short-lived OAuth code immediately after the redirect."""
    if not all((client_id, client_secret, code, redirect_uri)):
        raise CTraderAuthError("All OAuth exchange fields are required.")
    return _request_token({
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": redirect_uri,
        "client_id": client_id,
        "client_secret": client_secret,
    })


def refresh_access_token(*, client_id: str, client_secret: str, refresh_token: str) -> OAuthTokens:
    """Refresh an access token; persist the newly rotated refresh token securely."""
    if not all((client_id, client_secret, refresh_token)):
        raise CTraderAuthError("Client ID, client secret and refresh token are required.")
    return _request_token({
        "grant_type": "refresh_token",
        "refresh_token": refresh_token,
        "client_id": client_id,
        "client_secret": client_secret,
    }, method="POST")


def require_demo_account(account_is_live: bool, *, mode: str = DEMO_MODE) -> None:
    """Fail closed unless both configured mode and broker account are demo."""
    if mode != DEMO_MODE:
        raise CTraderAuthError("Only DEMO mode is permitted.")
    if account_is_live is not False:
        raise CTraderAuthError("Refusing connection: selected cTrader account is not confirmed DEMO.")


def select_demo_account(accounts, account_id):
    """Select one explicitly identified demo account; missing isLive is not trusted."""
    if isinstance(account_id, bool) or not isinstance(account_id, int) or account_id <= 0:
        raise CTraderAuthError("A positive cTrader account ID must be selected explicitly.")

    matches = []
    for account in accounts:
        if isinstance(account, dict):
            candidate_id = account.get("ctidTraderAccountId")
            has_live_flag = "isLive" in account
            is_live = account.get("isLive")
        else:
            candidate_id = getattr(account, "ctidTraderAccountId", None)
            has_field = getattr(account, "HasField", None)
            if callable(has_field):
                try:
                    has_live_flag = bool(has_field("isLive"))
                except (ValueError, TypeError):
                    has_live_flag = False
            else:
                has_live_flag = hasattr(account, "isLive")
            is_live = getattr(account, "isLive", None)

        if candidate_id == account_id:
            matches.append((has_live_flag, is_live))

    if len(matches) != 1:
        raise CTraderAuthError("The selected account ID was not found exactly once in the authorised account list.")
    has_live_flag, is_live = matches[0]
    if not has_live_flag:
        raise CTraderAuthError("Refusing account: cTrader did not explicitly provide the isLive field.")
    require_demo_account(is_live, mode=DEMO_MODE)
    return account_id
