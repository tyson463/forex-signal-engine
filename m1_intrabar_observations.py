"""Durable, idempotent storage for research-only M1 intrabar candidates."""
from __future__ import annotations

import json
from math import isfinite

from m1_intrabar_engine import STRATEGY_VERSION


def ensure_intrabar_observation_schema(conn):
    """Create a separate observation table; it never reserves or executes orders."""
    conn.execute("""
        CREATE TABLE IF NOT EXISTS m1_intrabar_observations (
            account_id BIGINT NOT NULL CHECK (account_id > 0),
            symbol TEXT NOT NULL,
            candle_timestamp BIGINT NOT NULL,
            strategy_version TEXT NOT NULL,
            signal TEXT NOT NULL CHECK (signal IN ('BUY', 'SELL')),
            observed_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            decision JSONB NOT NULL,
            PRIMARY KEY (account_id, symbol, candle_timestamp, strategy_version)
        )
    """)


def record_intrabar_candidate(conn, *, account_id, decision):
    """Persist one DEMO shadow candidate per symbol/candle/version.

    Returns True only for the first durable observation. This table is
    deliberately separate from m1_intrabar_entry_claims: observing a signal
    must never consume an execution claim.
    """
    if isinstance(account_id, bool) or not isinstance(account_id, int) or account_id <= 0:
        raise ValueError("a verified positive DEMO account ID is required")
    if not isinstance(decision, dict) or decision.get("signal") not in {"BUY", "SELL"}:
        return False
    if decision.get("mode") != "DEMO" or decision.get("research_only") is not True:
        raise ValueError("only explicit DEMO research candidates may be recorded")
    if (
        decision.get("execution_enabled") is not False
        or decision.get("orders_submitted") is not False
        or decision.get("live_trading_enabled") is not False
    ):
        raise ValueError("intrabar observations must remain non-executable and non-live")
    symbol = str(decision.get("symbol") or "").strip().upper()
    stamp = decision.get("candle_timestamp")
    version = str(decision.get("strategy_version") or "").strip()
    if not symbol or isinstance(stamp, bool) or not isinstance(stamp, int) or stamp <= 0 or not version:
        raise ValueError("candidate symbol, candle timestamp and strategy version are required")

    row = conn.execute("""
        INSERT INTO m1_intrabar_observations
            (account_id, symbol, candle_timestamp, strategy_version, signal, decision)
        VALUES (%s, %s, %s, %s, %s, %s::jsonb)
        ON CONFLICT (account_id, symbol, candle_timestamp, strategy_version) DO NOTHING
        RETURNING account_id
    """, (
        account_id, symbol, stamp, version, decision["signal"],
        json.dumps(decision, sort_keys=True, separators=(",", ":")),
    )).fetchone()
    return row is not None



def ensure_intrabar_candle_schema(conn):
    """Create append-only completed M1 candle storage for later outcome analysis."""
    conn.execute("""
        CREATE TABLE IF NOT EXISTS m1_intrabar_candles (
            account_id BIGINT NOT NULL CHECK (account_id > 0),
            symbol TEXT NOT NULL,
            candle_timestamp BIGINT NOT NULL,
            strategy_version TEXT NOT NULL,
            bid_open DOUBLE PRECISION NOT NULL,
            bid_high DOUBLE PRECISION NOT NULL,
            bid_low DOUBLE PRECISION NOT NULL,
            bid_close DOUBLE PRECISION NOT NULL,
            ask_open DOUBLE PRECISION,
            ask_high DOUBLE PRECISION,
            ask_low DOUBLE PRECISION,
            ask_close DOUBLE PRECISION,
            completed_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            PRIMARY KEY (account_id, symbol, candle_timestamp, strategy_version),
            CHECK (bid_high >= bid_low),
            CHECK (bid_open > 0 AND bid_high > 0 AND bid_low > 0 AND bid_close > 0)
        )
    """)


def record_intrabar_candle(
    conn, *, account_id, candle, strategy_version=STRATEGY_VERSION,
):
    """Persist one completed bid/ask M1 bar; duplicates are harmless."""
    if isinstance(account_id, bool) or not isinstance(account_id, int) or account_id <= 0:
        raise ValueError("a verified positive DEMO account ID is required")
    if not isinstance(candle, dict) or candle.get("complete") is not True:
        return False
    symbol = str(candle.get("symbol") or "").strip().upper()
    stamp = candle.get("timestamp")
    version = str(strategy_version or "").strip()
    if (
        not symbol
        or isinstance(stamp, bool)
        or not isinstance(stamp, int)
        or stamp <= 0
        or not version
    ):
        raise ValueError("completed candle identity is invalid")

    def positive(value, field, optional=False):
        if value is None and optional:
            return None
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(f"{field} must be numeric")
        number = float(value)
        if not isfinite(number) or number <= 0:
            raise ValueError(f"{field} must be finite and positive")
        return number

    bid_open = positive(candle.get("open"), "bid_open")
    bid_high = positive(candle.get("high"), "bid_high")
    bid_low = positive(candle.get("low"), "bid_low")
    bid_close = positive(candle.get("close"), "bid_close")
    if bid_high < bid_low or not bid_low <= bid_open <= bid_high or not bid_low <= bid_close <= bid_high:
        raise ValueError("completed bid candle OHLC values are inconsistent")
    ask_values = [
        positive(candle.get(key), key, optional=True)
        for key in ("ask_open", "ask_high", "ask_low", "ask_close")
    ]
    if any(value is None for value in ask_values) and not all(value is None for value in ask_values):
        raise ValueError("ask OHLC values must be all present or all absent")
    if all(value is not None for value in ask_values):
        ask_open, ask_high, ask_low, ask_close = ask_values
        if (
            ask_high < ask_low
            or not ask_low <= ask_open <= ask_high
            or not ask_low <= ask_close <= ask_high
        ):
            raise ValueError("completed ask candle OHLC values are inconsistent")
    else:
        ask_open = ask_high = ask_low = ask_close = None

    row = conn.execute("""
        INSERT INTO m1_intrabar_candles (
            account_id, symbol, candle_timestamp, strategy_version,
            bid_open, bid_high, bid_low, bid_close,
            ask_open, ask_high, ask_low, ask_close
        )
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT (account_id, symbol, candle_timestamp, strategy_version) DO NOTHING
        RETURNING account_id
    """, (
        account_id, symbol, stamp, version,
        bid_open, bid_high, bid_low, bid_close,
        ask_open, ask_high, ask_low, ask_close,
    )).fetchone()
    if stamp % 86400 == 0:
        # Keep the free-tier database bounded without a separate cleanup worker.
        conn.execute("""
            DELETE FROM m1_intrabar_candles
            WHERE candle_timestamp < EXTRACT(EPOCH FROM NOW() - INTERVAL '30 days')::BIGINT
        """)
        conn.execute("""
            DELETE FROM m1_intrabar_observations
            WHERE candle_timestamp < EXTRACT(EPOCH FROM NOW() - INTERVAL '30 days')::BIGINT
        """)
    return row is not None
