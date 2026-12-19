"""Durable, idempotent storage for research-only M1 intrabar candidates."""
from __future__ import annotations

import json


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
