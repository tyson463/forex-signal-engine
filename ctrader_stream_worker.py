"""Standalone single-candle M1 worker with explicitly gated DEMO execution.

Run as a Render Background Worker only after its environment and resource cost
are explicitly approved. Execution is disabled unless both DEMO switches are
enabled; all orders still pass the existing protected DEMO executor.
"""
from __future__ import annotations

import json
import logging
import os
import queue
import signal
import threading
from datetime import datetime, timedelta, timezone

import psycopg
from cryptography.fernet import Fernet, InvalidToken

from ctrader_auth import CTraderAuthError, refresh_access_token, select_demo_account
from ctrader_accounts import discover_authorized_accounts
from ctrader_historical_data import fetch_demo_historical_candles
from ctrader_demo_spot_stream import CTraderDemoSpotStream
from m1_shadow_pipeline import M1ShadowPipeline
from config import EXECUTION_SYMBOLS
from candle_demo_execution import execute_completed_candle

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)
logger = logging.getLogger("ctrader-shadow-worker")
STOP = threading.Event()
DECISIONS = queue.Queue(maxsize=1000)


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


def _ensure_shadow_schema():
    with _db() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS candle_shadow_decisions (
                id BIGSERIAL PRIMARY KEY,
                symbol TEXT NOT NULL,
                candle_timestamp BIGINT NOT NULL,
                signal TEXT NOT NULL,
                strategy_version TEXT NOT NULL,
                decision JSONB NOT NULL,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                UNIQUE (symbol, candle_timestamp, strategy_version)
            )
        """)


def _record_shadow_decision(decision):
    # Persist one research-only outcome per symbol/bar; never creates orders.
    symbol = str(decision.get("symbol") or "").upper()
    candle_timestamp = decision.get("candle_timestamp")
    signal = str(decision.get("signal") or "WAIT").upper()
    version = str(decision.get("strategy_version") or "single-candle-impulse-0.1")
    if not symbol or isinstance(candle_timestamp, bool) or not isinstance(candle_timestamp, int):
        logger.error("Skipping malformed shadow decision persistence")
        return
    safe_decision = {key: value for key, value in decision.items() if not key.startswith("_")}
    with _db() as conn:
        conn.execute("""
            INSERT INTO candle_shadow_decisions
                (symbol, candle_timestamp, signal, strategy_version, decision)
            VALUES (%s, %s, %s, %s, %s::jsonb)
            ON CONFLICT (symbol, candle_timestamp, strategy_version) DO NOTHING
        """, (symbol, candle_timestamp, signal, version, json.dumps(safe_decision, default=str)))
    logger.info(
        "SHADOW symbol=%s candle=%s signal=%s reason=%s research_only=%s",
        symbol, candle_timestamp, signal, decision.get("reason"),
        decision.get("research_only"),
    )


def main():
    client_id = _required("CTRADER_CLIENT_ID")
    client_secret = _required("CTRADER_CLIENT_SECRET")
    if os.getenv("MODE", "DEMO").strip().upper() != "DEMO":
        raise RuntimeError("Candle worker refuses to start outside DEMO mode.")
    if os.getenv("LIVE_TRADING_ENABLED", "false").strip().lower() == "true":
        raise RuntimeError("Candle worker refuses to start while live trading is enabled.")
    token = _token_provider()
    account_result = discover_authorized_accounts(
        client_id=client_id, client_secret=client_secret, access_token=token,
    )
    accounts = account_result.get("accounts", [])
    demo_accounts = [
        item for item in accounts
        if item.get("classification_confirmed") is True
        and item.get("isLive") is False
        and isinstance(item.get("ctidTraderAccountId"), int)
        and item.get("ctidTraderAccountId") > 0
    ]
    if len(demo_accounts) != 1:
        raise CTraderAuthError(
            "Exactly one explicitly classified DEMO account is required by the candle worker."
        )
    account_id = int(demo_accounts[0]["ctidTraderAccountId"])
    select_demo_account(accounts, account_id)
    _ensure_shadow_schema()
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

    def enqueue_decision(decision):
        try:
            DECISIONS.put_nowait(decision)
        except queue.Full:
            # Fail closed: a dropped signal is preferable to an unbounded queue.
            logger.error("Decision queue full; dropping completed candle signal.")

    stream = CTraderDemoSpotStream(
        client_id=client_id, client_secret=client_secret,
        account_id=account_id, accounts=accounts,
        token_provider=_token_provider, pipeline=pipeline,
        symbols=EXECUTION_SYMBOLS, on_decision=enqueue_decision,
    )

    def shutdown(_signum, _frame):
        if not STOP.is_set():
            logger.info("Stopping DEMO shadow stream")
            STOP.set()
            stream.stop()

    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)
    stream.start()
    execution_enabled = (
        os.getenv("DEMO_AUTONOMOUS_TRADING_ENABLED", "false").strip().lower() == "true"
        and os.getenv("ENABLE_CANDLE_DEMO_EXECUTION", "false").strip().lower() == "true"
    )
    logger.info(
        "DEMO candle worker started; execution_enabled=%s live_trading_enabled=false",
        execution_enabled,
    )
    while not STOP.wait(1):
        status = stream.status()
        if not status["market_data_usable"]:
            logger.warning("DEMO market feed not ready: %s", status)
        try:
            decision = DECISIONS.get_nowait()
        except queue.Empty:
            continue
        try:
            _record_shadow_decision(decision)
            if execution_enabled and decision.get("signal") in {"BUY", "SELL"}:
                result = execute_completed_candle(
                    decision=decision, account_id=account_id,
                    token_provider=_token_provider, db_connect=_db,
                )
                logger.info(
                    "CANDLE_ORDER_RESULT symbol=%s signal=%s result=%s",
                    decision.get("symbol"), decision.get("signal"),
                    json.dumps(result, default=str)[:1200],
                )
        except Exception as exc:
            logger.exception(
                "Completed candle processing failed closed for %s: %s",
                decision.get("symbol"), str(exc)[:240],
            )
        finally:
            DECISIONS.task_done()
    logger.info("DEMO candle worker stopped")


if __name__ == "__main__":
    main()
