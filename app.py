"""Minimal secure cTrader OAuth callback service. Demo-only; no order routes."""
from __future__ import annotations

import hashlib
import os
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode

import psycopg
from cryptography.fernet import Fernet, InvalidToken
from fastapi import FastAPI, Header, HTTPException, Query
from fastapi.responses import HTMLResponse, RedirectResponse

from ctrader_auth import CTraderAuthError, exchange_authorization_code
from oauth_security import generate_oauth_state, validate_oauth_state, validate_redirect_uri

app = FastAPI(title="Forex Signal Engine OAuth", docs_url=None, redoc_url=None)


def _required(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise RuntimeError(f"Missing required environment variable: {name}")
    return value


def _connect():
    return psycopg.connect(_required("DATABASE_URL"), connect_timeout=10)


def _cipher() -> Fernet:
    try:
        return Fernet(_required("TOKEN_ENCRYPTION_KEY").encode("ascii"))
    except (ValueError, TypeError) as exc:
        raise RuntimeError("TOKEN_ENCRYPTION_KEY must be a valid Fernet key.") from exc


def _state_hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _init_schema() -> None:
    with _connect() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS oauth_pending_states (
                state_hash TEXT PRIMARY KEY,
                expires_at TIMESTAMPTZ NOT NULL
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS ctrader_credentials (
                id SMALLINT PRIMARY KEY CHECK (id = 1),
                access_token_enc TEXT NOT NULL,
                refresh_token_enc TEXT NOT NULL,
                token_type TEXT NOT NULL,
                expires_at TIMESTAMPTZ NOT NULL,
                updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
        """)


@app.get("/health")
def health():
    return {"status": "ok", "mode": "DEMO", "live_trading_enabled": False}


@app.get("/oauth/start")
def oauth_start(x_start_key: str | None = Header(default=None)):
    if not x_start_key or not hashlib.sha256(x_start_key.encode()).digest() == hashlib.sha256(_required("OAUTH_START_KEY").encode()).digest():
        raise HTTPException(status_code=401, detail="Authorization required")
    redirect_uri = validate_redirect_uri(_required("CTRADER_REDIRECT_URI"))
    state = generate_oauth_state()
    _init_schema()
    with _connect() as conn:
        conn.execute("DELETE FROM oauth_pending_states WHERE expires_at < NOW()")
        conn.execute(
            "INSERT INTO oauth_pending_states (state_hash, expires_at) VALUES (%s, %s)",
            (_state_hash(state), datetime.now(timezone.utc) + timedelta(minutes=10)),
        )
    query = urlencode({
        "client_id": _required("CTRADER_CLIENT_ID"),
        "redirect_uri": redirect_uri,
        "scope": "trading",
        "product": "web",
        "state": state,
    })
    return RedirectResponse("https://id.ctrader.com/my/settings/openapi/grantingaccess/?" + query, status_code=302)


@app.get("/oauth/callback", response_class=HTMLResponse)
def oauth_callback(
    code: str | None = Query(default=None),
    state: str | None = Query(default=None),
    error: str | None = Query(default=None),
    errorCode: str | None = Query(default=None),
):
    if error or errorCode:
        raise HTTPException(status_code=400, detail="cTrader authorization was not completed.")
    if not code or not state:
        raise HTTPException(status_code=400, detail="Missing OAuth callback parameters.")
    redirect_uri = validate_redirect_uri(_required("CTRADER_REDIRECT_URI"))
    _init_schema()
    with _connect() as conn:
        row = conn.execute(
            "DELETE FROM oauth_pending_states WHERE state_hash = %s AND expires_at > NOW() RETURNING state_hash",
            (_state_hash(state),),
        ).fetchone()
    if not row:
        raise HTTPException(status_code=400, detail="OAuth state expired or already used.")
    # Constant-time comparison is retained as an explicit second fail-closed check.
    validate_oauth_state(state, state)
    try:
        tokens = exchange_authorization_code(
            client_id=_required("CTRADER_CLIENT_ID"),
            client_secret=_required("CTRADER_CLIENT_SECRET"),
            code=code,
            redirect_uri=redirect_uri,
        )
        cipher = _cipher()
        access_enc = cipher.encrypt(tokens.access_token.encode()).decode()
        refresh_enc = cipher.encrypt(tokens.refresh_token.encode()).decode()
        expiry = datetime.now(timezone.utc) + timedelta(seconds=tokens.expires_in)
        with _connect() as conn:
            conn.execute("""
                INSERT INTO ctrader_credentials
                    (id, access_token_enc, refresh_token_enc, token_type, expires_at, updated_at)
                VALUES (1, %s, %s, %s, %s, NOW())
                ON CONFLICT (id) DO UPDATE SET
                    access_token_enc = EXCLUDED.access_token_enc,
                    refresh_token_enc = EXCLUDED.refresh_token_enc,
                    token_type = EXCLUDED.token_type,
                    expires_at = EXCLUDED.expires_at,
                    updated_at = NOW()
            """, (access_enc, refresh_enc, tokens.token_type, expiry))
    except (CTraderAuthError, RuntimeError, InvalidToken) as exc:
        raise HTTPException(status_code=502, detail="Secure cTrader token exchange or storage failed.") from exc
    return HTMLResponse(
        "<h2>cTrader authorization received</h2><p>Encrypted credentials stored. "
        "This service is in DEMO-only mode. You may close this page.</p>",
        headers={"Cache-Control": "no-store", "Pragma": "no-cache"},
    )
