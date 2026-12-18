"""Standalone DEMO candle-shadow stream worker.

Run as a Render Background Worker only after its environment and resource cost
are explicitly approved. It never submits orders.
"""
from __future__ import annotations

import logging
import os
import signal
import threading
from datetime import datetime, timedelta, timezone

import psycopg
from cryptography.fernet import Fernet, InvalidToken

from ctrader_auth import CTraderAuthError, refresh_access_token
from ctrader_accounts import discover_authorized_accounts
from ctrader_historical_data import fetch_demo_historical_candles
from ctrader_demo_spot_stream import CTraderDemoSpotStream
from m1_shadow_pipeline import M1ShadowPipeline
from config import EXECUTION_SYMBOLS

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)
logger = logging.getLogger("ctrader-shadow-worker")
STOP = threading.Event()


def _required(name):
    value = os.getenv(name, "").strip()
    if not value:
        raise RuntimeError("Missing required worker environment variable: " + name)
    return value


def _db():
    return psycopg.connect(_required("DATABASE_URL"), connect_timeout=10)


def _cipher():
    return Fernet(_required("TOKEN_ENCRYPTION_KEY").encode("ascii"))


def _token_provider():
    """Load encrypted OAuth credentials and persist any rotated refresh token."""
    with _db() as conn:
        row = conn.execute("""
            SELECT access_token_enc, refresh_token_enc, token_type, expires_at
            FROM ctrader_credentials WHERE id = 1
        """).fetchone()
    if not row:
        raise CTraderAuthError("No stored cTrader OAuth credentials.")
    access_enc, refresh_enc, token_type, expires_at = row
    cipher = _cipher()
    try:
        access = cipher.decrypt(access_enc.encode("ascii")).decode("utf-8")
        refresh = cipher.decrypt(refresh_enc.encode("ascii")).decode("utf-8")
    except (InvalidToken, UnicodeError) as exc:
        raise CTraderAuthError("Stored cTrader OAuth credentials cannot be decrypted.") from exc
    expiry = expires_at if expires_at.tzinfo else expires_at.replace(tzinfo=timezone.utc)
    if expiry <= datetime.now(timezone.utc) + timedelta(minutes=5):
        tokens = refresh_access_token(
            client_id=_required("CTRADER_CLIENT_ID"),
            client_secret=_required("CTRADER_CLIENT_SECRET"),
            refresh_token=refresh,
        )
        access, refresh, token_type = tokens.access_token, tokens.refresh_token, tokens.token_type
        expiry = datetime.now(timezone.utc) + timedelta(seconds=tokens.expires_in)
        with _db() as conn:
            conn.execute("""
                UPDATE ctrader_credentials
                SET access_token_enc=%s, refresh_token_enc=%s, token_type=%s,
                    expires_at=%s, updated_at=NOW()
                WHERE id=1
            """, (
                cipher.encrypt(access.encode()).decode(),
                cipher.encrypt(refresh.encode()).decode(),
                token_type, expiry,
            ))
    return access


def _record_shadow_decision(decision):
    # Structured log only for this first shadow run; no order or position side effects.
    logger.info(
        "SHADOW symbol=%s candle=%s signal=%s reason=%s research_only=%s",
        decision.get("symbol"), decision.get("candle_timestamp"),
        decision.get("signal"), decision.get("reason"),
        decision.get("research_only"),
    )


def main():
    client_id = _required("CTRADER_CLIENT_ID")
    client_secret = _required("CTRADER_CLIENT_SECRET")
    account_id = int(_required("CTRADER_DEMO_ACCOUNT_ID"))
    token = _token_provider()
    account_result = discover_authorized_accounts(
        client_id=client_id, client_secret=client_secret, access_token=token,
    )
    accounts = account_result.get("accounts", [])
    pipeline = M1ShadowPipeline(atr_period=14, history_size=240)

    # Warm the ATR/history window with completed broker M1 bars before subscribing.
    for symbol in EXECUTION_SYMBOLS:
        history = fetch_demo_historical_candles(
            client_id=client_id, client_secret=client_secret,
            access_token=_token_provider(), account_id=account_id,
            symbol=symbol, period="M1", count=200,
        )
        count = pipeline.seed_history(symbol, history["candles"])
        if count < 15:
            raise CTraderAuthError("Insufficient completed M1 history for " + symbol)
        logger.info("Warmed %s with %d completed DEMO M1 candles", symbol, count)

    stream = CTraderDemoSpotStream(
        client_id=client_id, client_secret=client_secret,
        account_id=account_id, accounts=accounts,
        token_provider=_token_provider, pipeline=pipeline,
        symbols=EXECUTION_SYMBOLS, on_decision=_record_shadow_decision,
    )

    def shutdown(_signum, _frame):
        if not STOP.is_set():
            logger.info("Stopping DEMO shadow stream")
            STOP.set()
            stream.stop()

    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)
    stream.start()
    logger.info("DEMO shadow worker started; execution_enabled=false")
    while not STOP.wait(5):
        status = stream.status()
        if not status["market_data_usable"]:
            logger.warning("DEMO market feed not ready: %s", status)
    logger.info("DEMO shadow worker stopped")


if __name__ == "__main__":
    main()
