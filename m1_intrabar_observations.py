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
    ensure_intrabar_outcome_schema(conn)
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


def ensure_intrabar_outcome_schema(conn):
    """Create measured MFE/MAE outcome rows for shadow candidates."""
    conn.execute("""
        CREATE TABLE IF NOT EXISTS m1_intrabar_outcomes (
            account_id BIGINT NOT NULL CHECK (account_id > 0),
            symbol TEXT NOT NULL,
            candidate_candle_timestamp BIGINT NOT NULL,
            strategy_version TEXT NOT NULL,
            signal TEXT NOT NULL CHECK (signal IN ('BUY', 'SELL')),
            horizon_minutes SMALLINT NOT NULL CHECK (horizon_minutes IN (1, 3, 5, 10)),
            favorable_excursion_pips DOUBLE PRECISION NOT NULL,
            adverse_excursion_pips DOUBLE PRECISION NOT NULL,
            final_move_pips DOUBLE PRECISION NOT NULL,
            bars_observed SMALLINT NOT NULL,
            measured_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            PRIMARY KEY (
                account_id, symbol, candidate_candle_timestamp,
                strategy_version, horizon_minutes
            )
        )
    """)


def calculate_intrabar_outcome(decision, bars, *, horizon_minutes):
    """Measure conservative next-full-minute MFE/MAE without assuming TP/SL."""
    if isinstance(horizon_minutes, bool) or horizon_minutes not in {1, 3, 5, 10}:
        raise ValueError("outcome horizon must be 1, 3, 5, or 10 minutes")
    if not isinstance(decision, dict):
        return None
    signal = decision.get("signal")
    if signal not in {"BUY", "SELL"}:
        return None
    stamp = decision.get("candle_timestamp")
    entry = decision.get("entry_reference")
    pip = decision.get("pip_size")
    if (
        isinstance(stamp, bool) or not isinstance(stamp, int) or stamp <= 0
        or isinstance(entry, bool) or not isinstance(entry, (int, float))
        or isinstance(pip, bool) or not isinstance(pip, (int, float))
        or not isfinite(float(entry)) or not isfinite(float(pip))
        or float(entry) <= 0 or float(pip) <= 0
    ):
        return None
    by_stamp = {int(row["candle_timestamp"]): row for row in bars}
    expected = [stamp + 60 * offset for offset in range(1, horizon_minutes + 1)]
    if any(value not in by_stamp for value in expected):
        return None
    window = [by_stamp[value] for value in expected]
    entry = float(entry)
    pip = float(pip)
    if signal == "BUY":
        highs = [row.get("bid_high") for row in window]
        lows = [row.get("bid_low") for row in window]
        close = window[-1].get("bid_close")
        if any(value is None for value in highs + lows) or close is None:
            return None
        favorable = max(0.0, (max(highs) - entry) / pip)
        adverse = max(0.0, (entry - min(lows)) / pip)
        final_move = (close - entry) / pip
    else:
        highs = [row.get("ask_high") for row in window]
        lows = [row.get("ask_low") for row in window]
        close = window[-1].get("ask_close")
        if any(value is None for value in highs + lows) or close is None:
            return None
        favorable = max(0.0, (entry - min(lows)) / pip)
        adverse = max(0.0, (max(highs) - entry) / pip)
        final_move = (entry - close) / pip
    values = (favorable, adverse, final_move)
    if not all(isfinite(value) for value in values):
        return None
    return {
        "signal": signal,
        "horizon_minutes": horizon_minutes,
        "favorable_excursion_pips": round(favorable, 3),
        "adverse_excursion_pips": round(adverse, 3),
        "final_move_pips": round(final_move, 3),
        "bars_observed": horizon_minutes,
    }


def measure_intrabar_outcomes_for_candle(
    conn, *, account_id, symbol, candle_timestamp, strategy_version=STRATEGY_VERSION,
):
    """Measure any 1/3/5/10-minute horizons that became complete at this bar."""
    candidates = conn.execute("""
        SELECT candle_timestamp, decision
        FROM m1_intrabar_observations
        WHERE account_id=%s AND symbol=%s AND strategy_version=%s
          AND candle_timestamp >= %s AND candle_timestamp < %s
        ORDER BY candle_timestamp
    """, (
        account_id, symbol, strategy_version,
        candle_timestamp - 10 * 60, candle_timestamp,
    )).fetchall()
    if not candidates:
        return 0
    oldest = min(int(row[0]) for row in candidates)
    bars = conn.execute("""
        SELECT candle_timestamp, bid_high, bid_low, bid_close,
               ask_high, ask_low, ask_close
        FROM m1_intrabar_candles
        WHERE account_id=%s AND symbol=%s AND strategy_version=%s
          AND candle_timestamp > %s AND candle_timestamp <= %s
        ORDER BY candle_timestamp
    """, (
        account_id, symbol, strategy_version, oldest, candle_timestamp,
    )).fetchall()
    bar_rows = [
        {
            "candle_timestamp": int(row[0]),
            "bid_high": float(row[1]),
            "bid_low": float(row[2]),
            "bid_close": float(row[3]),
            "ask_high": float(row[4]) if row[4] is not None else None,
            "ask_low": float(row[5]) if row[5] is not None else None,
            "ask_close": float(row[6]) if row[6] is not None else None,
        }
        for row in bars
    ]
    inserted = 0
    for candidate_stamp, decision_value in candidates:
        decision = decision_value if isinstance(decision_value, dict) else json.loads(decision_value)
        for horizon in (1, 3, 5, 10):
            if candle_timestamp < int(candidate_stamp) + horizon * 60:
                continue
            outcome = calculate_intrabar_outcome(
                decision, bar_rows, horizon_minutes=horizon
            )
            if outcome is None:
                continue
            row = conn.execute("""
                INSERT INTO m1_intrabar_outcomes (
                    account_id, symbol, candidate_candle_timestamp,
                    strategy_version, signal, horizon_minutes,
                    favorable_excursion_pips, adverse_excursion_pips,
                    final_move_pips, bars_observed
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (
                    account_id, symbol, candidate_candle_timestamp,
                    strategy_version, horizon_minutes
                ) DO NOTHING
                RETURNING account_id
            """, (
                account_id, symbol, int(candidate_stamp), strategy_version,
                outcome["signal"], horizon,
                outcome["favorable_excursion_pips"],
                outcome["adverse_excursion_pips"],
                outcome["final_move_pips"], outcome["bars_observed"],
            )).fetchone()
            inserted += int(row is not None)
    return inserted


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
        conn.execute("""
            DELETE FROM m1_intrabar_outcomes
            WHERE candidate_candle_timestamp < EXTRACT(EPOCH FROM NOW() - INTERVAL '30 days')::BIGINT
        """)
        conn.execute("""
            DELETE FROM m1_intrabar_entry_claims
            WHERE candle_timestamp < EXTRACT(EPOCH FROM NOW() - INTERVAL '30 days')::BIGINT
        """)
    return row is not None



def summarize_intrabar_outcomes(conn, *, account_id, days=30):
    """Summarise research outcomes without presenting them as executable win rates."""
    if isinstance(account_id, bool) or not isinstance(account_id, int) or account_id <= 0:
        raise ValueError("a verified positive DEMO account ID is required")
    if isinstance(days, bool) or not isinstance(days, int) or not 1 <= days <= 30:
        raise ValueError("outcome summary days must be between 1 and 30")
    rows = conn.execute("""
        SELECT signal, horizon_minutes, COUNT(*),
               AVG(favorable_excursion_pips),
               AVG(adverse_excursion_pips),
               AVG(final_move_pips),
               AVG(CASE WHEN final_move_pips > 0 THEN 1.0 ELSE 0.0 END)
        FROM m1_intrabar_outcomes
        WHERE account_id=%s
          AND measured_at >= NOW() - (%s * INTERVAL '1 day')
        GROUP BY signal, horizon_minutes
        ORDER BY signal, horizon_minutes
    """, (account_id, days)).fetchall()
    return [
        {
            "signal": row[0],
            "horizon_minutes": int(row[1]),
            "sample_count": int(row[2]),
            "average_favorable_excursion_pips": round(float(row[3]), 3),
            "average_adverse_excursion_pips": round(float(row[4]), 3),
            "average_final_move_pips": round(float(row[5]), 3),
            "positive_final_move_rate_pct": round(float(row[6]) * 100.0, 2),
        }
        for row in rows
    ]
