"""Two-sided, spread-aware forward outcomes for every completed M1 candle.

This journal is research-only. It never gates, changes, or submits a trade.
Each candle records both hypothetical BUY and SELL entries at executable prices.
"""
from __future__ import annotations

from datetime import datetime, timezone
from math import isfinite
import json


HORIZONS = (("5m", 300), ("15m", 900), ("1h", 3600), ("4h", 14400))


def ensure_directional_outcome_schema(conn):
    conn.execute("""
        CREATE TABLE IF NOT EXISTS directional_outcome_observations (
            id BIGSERIAL PRIMARY KEY,
            account_id BIGINT NOT NULL,
            symbol TEXT NOT NULL,
            strategy_version TEXT NOT NULL,
            candle_timestamp BIGINT NOT NULL,
            observed_at TIMESTAMPTZ NOT NULL,
            side TEXT NOT NULL CHECK (side IN ('BUY', 'SELL')),
            engine_signal TEXT NOT NULL DEFAULT 'WAIT' CHECK (engine_signal IN ('BUY', 'SELL', 'WAIT')),
            decision_context JSONB NOT NULL DEFAULT '{}'::jsonb,
            entry_price DOUBLE PRECISION NOT NULL,
            bid DOUBLE PRECISION NOT NULL,
            ask DOUBLE PRECISION NOT NULL,
            spread_price DOUBLE PRECISION NOT NULL,
            pip_size DOUBLE PRECISION NOT NULL,
            outcome_5m_pips DOUBLE PRECISION,
            outcome_15m_pips DOUBLE PRECISION,
            outcome_1h_pips DOUBLE PRECISION,
            outcome_4h_pips DOUBLE PRECISION,
            resolved_5m_at TIMESTAMPTZ,
            resolved_15m_at TIMESTAMPTZ,
            resolved_1h_at TIMESTAMPTZ,
            resolved_4h_at TIMESTAMPTZ,
            elapsed_5m_seconds DOUBLE PRECISION,
            elapsed_15m_seconds DOUBLE PRECISION,
            elapsed_1h_seconds DOUBLE PRECISION,
            elapsed_4h_seconds DOUBLE PRECISION,
            UNIQUE (account_id, symbol, strategy_version, candle_timestamp, side)
        )
    """)
    conn.execute("ALTER TABLE directional_outcome_observations ADD COLUMN IF NOT EXISTS engine_signal TEXT NOT NULL DEFAULT 'WAIT'")
    conn.execute("ALTER TABLE directional_outcome_observations ADD COLUMN IF NOT EXISTS decision_context JSONB NOT NULL DEFAULT '{}'::jsonb")
    conn.execute("""
        CREATE INDEX IF NOT EXISTS directional_outcomes_pending_idx
        ON directional_outcome_observations (account_id, symbol, observed_at)
    """)


def record_two_sided_observation(conn, *, account_id, symbol, strategy_version,
                                 candle_timestamp, bid, ask, pip_size, observed_at=None,
                                 engine_signal="WAIT", decision_context=None):
    """Record both sides regardless of the engine's chosen signal, including WAIT."""
    bid, ask, pip_size = float(bid), float(ask), float(pip_size)
    if (isinstance(account_id, bool) or int(account_id) <= 0
            or not symbol or not strategy_version
            or not isfinite(bid) or not isfinite(ask) or bid <= 0 or ask < bid
            or not isfinite(pip_size) or pip_size <= 0
            or engine_signal not in {"BUY", "SELL", "WAIT"}
            or (decision_context is not None and not isinstance(decision_context, dict))):
        raise ValueError("Valid account, symbol, strategy, bid/ask and pip size are required.")
    stamp = int(candle_timestamp)
    if stamp <= 0:
        raise ValueError("candle_timestamp must be positive.")
    now = observed_at or datetime.now(timezone.utc)
    inserted = 0
    for side, entry in (("BUY", ask), ("SELL", bid)):
        result = conn.execute("""
            INSERT INTO directional_outcome_observations (
                account_id, symbol, strategy_version, candle_timestamp,
                observed_at, side, entry_price, bid, ask, spread_price, pip_size,
                engine_signal, decision_context
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (account_id, symbol, strategy_version, candle_timestamp, side)
            DO NOTHING
        """, (int(account_id), str(symbol).upper(), str(strategy_version),
              stamp, now, side, entry, bid, ask, ask - bid, pip_size,
              engine_signal, json.dumps(decision_context or {}, default=str)))
        inserted += max(int(getattr(result, "rowcount", 0)), 0)
    return inserted


def resolve_two_sided_observations(conn, *, account_id, symbol, bid, ask, now=None):
    """Resolve matured markouts using BUY exits at bid and SELL exits at ask."""
    bid, ask = float(bid), float(ask)
    if not isfinite(bid) or not isfinite(ask) or bid <= 0 or ask < bid:
        raise ValueError("A valid bid/ask quote is required.")
    now = now or datetime.now(timezone.utc)
    resolved = {}
    for label, seconds in HORIZONS:
        outcome_col = f"outcome_{label}_pips"
        resolved_col = f"resolved_{label}_at"
        elapsed_col = f"elapsed_{label}_seconds"
        rows = conn.execute(
            f"""SELECT id, side, entry_price, pip_size
                FROM directional_outcome_observations
                WHERE account_id = %s AND symbol = %s
                  AND observed_at <= %s - (%s * INTERVAL '1 second')
                  AND {outcome_col} IS NULL""",
            (int(account_id), str(symbol).upper(), now, seconds),
        ).fetchall()
        count = 0
        for row_id, side, entry, pip_size in rows:
            exit_price = bid if side == "BUY" else ask
            signed_move = exit_price - float(entry) if side == "BUY" else float(entry) - exit_price
            pips = signed_move / float(pip_size)
            conn.execute(
                f"""UPDATE directional_outcome_observations
                    SET {outcome_col} = %s, {resolved_col} = %s,
                        {elapsed_col} = EXTRACT(EPOCH FROM (%s - observed_at))
                    WHERE id = %s AND {outcome_col} IS NULL""",
                (pips, now, now, int(row_id)),
            )
            count += 1
        resolved[label] = count
    return resolved
