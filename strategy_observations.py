"""Persistent, observation-only journal for independent strategy-lab signals."""
from __future__ import annotations

from datetime import datetime, timezone


def ensure_strategy_observation_schema(conn):
    conn.execute("""
        CREATE TABLE IF NOT EXISTS strategy_observations (
            id BIGSERIAL PRIMARY KEY,
            account_id BIGINT NOT NULL,
            symbol TEXT NOT NULL,
            strategy_name TEXT NOT NULL,
            side TEXT NOT NULL CHECK (side IN ('BUY', 'SELL')),
            strategy_lab_version TEXT NOT NULL,
            signal_bar_timestamp DOUBLE PRECISION NOT NULL,
            observed_at TIMESTAMPTZ NOT NULL,
            reference_entry_price DOUBLE PRECISION NOT NULL,
            bid DOUBLE PRECISION NOT NULL,
            ask DOUBLE PRECISION NOT NULL,
            spread_price DOUBLE PRECISION NOT NULL,
            spread_to_atr DOUBLE PRECISION NOT NULL,
            pip_size DOUBLE PRECISION,
            outcome_status TEXT NOT NULL DEFAULT 'PENDING'
                CHECK (outcome_status IN ('PENDING', 'RESOLVED')),
            outcome_15m_pips DOUBLE PRECISION,
            outcome_1h_pips DOUBLE PRECISION,
            outcome_4h_pips DOUBLE PRECISION,
            resolved_15m_at TIMESTAMPTZ,
            resolved_1h_at TIMESTAMPTZ,
            resolved_4h_at TIMESTAMPTZ,
            elapsed_15m_seconds DOUBLE PRECISION,
            elapsed_1h_seconds DOUBLE PRECISION,
            elapsed_4h_seconds DOUBLE PRECISION,
            UNIQUE (account_id, symbol, strategy_name, signal_bar_timestamp, strategy_lab_version)
        )
    """)
    # Safe additive migration for databases created before forward outcomes
    # were tracked. Each horizon is resolved independently and only once.
    for column, sql_type in (
        ("pip_size", "DOUBLE PRECISION"),
        ("outcome_15m_pips", "DOUBLE PRECISION"),
        ("outcome_1h_pips", "DOUBLE PRECISION"),
        ("outcome_4h_pips", "DOUBLE PRECISION"),
        ("resolved_15m_at", "TIMESTAMPTZ"),
        ("resolved_1h_at", "TIMESTAMPTZ"),
        ("resolved_4h_at", "TIMESTAMPTZ"),
        ("elapsed_15m_seconds", "DOUBLE PRECISION"),
        ("elapsed_1h_seconds", "DOUBLE PRECISION"),
        ("elapsed_4h_seconds", "DOUBLE PRECISION"),
    ):
        conn.execute(f"ALTER TABLE strategy_observations ADD COLUMN IF NOT EXISTS {column} {sql_type}")
    conn.execute("""
        CREATE INDEX IF NOT EXISTS strategy_observations_account_time_idx
        ON strategy_observations (account_id, observed_at DESC)
    """)


def record_strategy_observations(conn, *, account_id, symbol, strategy_research,
                                 m15_timestamp, bid, ask, observed_at=None,
                                 pip_position=None):
    """Store only actionable research signals; never creates or modifies orders."""
    if not isinstance(strategy_research, dict) or strategy_research.get("research_only") is not True:
        raise ValueError("Only explicitly research-only strategy results can be journaled.")
    if strategy_research.get("execution_enabled") is not False or strategy_research.get("orders_submitted") is not False:
        raise ValueError("Strategy execution must remain disabled.")
    bid, ask = float(bid), float(ask)
    if bid <= 0 or ask < bid:
        raise ValueError("A valid bid/ask quote is required.")
    clean_symbol = str(symbol).upper()
    if pip_position is None:
        if clean_symbol == "XAUUSD":
            raise ValueError("Gold observations require broker-reported pip_position.")
        pip_position = 2 if "JPY" in clean_symbol else 4
    if isinstance(pip_position, bool) or not isinstance(pip_position, int) or not 1 <= pip_position <= 10:
        raise ValueError("Broker pip_position is invalid.")
    pip_size = 10 ** (-pip_position)
    stamp = float(m15_timestamp)
    spread = ask - bid
    now = observed_at or datetime.now(timezone.utc)
    inserted = 0
    for name, item in strategy_research.get("signals", {}).items():
        side = item.get("signal")
        if side not in {"BUY", "SELL"}:
            continue
        entry = ask if side == "BUY" else bid
        result = conn.execute("""
            INSERT INTO strategy_observations (
                account_id, symbol, strategy_name, side, strategy_lab_version,
                signal_bar_timestamp, observed_at, reference_entry_price,
                bid, ask, spread_price, spread_to_atr, pip_size
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (account_id, symbol, strategy_name, signal_bar_timestamp, strategy_lab_version)
            DO NOTHING
        """, (
            int(account_id), str(symbol).upper(), name, side,
            str(strategy_research["strategy_lab_version"]), stamp, now,
            entry, bid, ask, spread, float(strategy_research["spread_to_atr"]), pip_size,
        ))
        inserted += max(int(getattr(result, "rowcount", 0)), 0)
    return inserted


def get_strategy_observation_summary(conn, *, account_id):
    rows = conn.execute("""
        SELECT strategy_name, side, symbol, COUNT(*) AS signals,
               COUNT(*) FILTER (WHERE outcome_15m_pips IS NOT NULL) AS n15,
               AVG(outcome_15m_pips), COUNT(*) FILTER (WHERE outcome_15m_pips > 0),
               AVG(elapsed_15m_seconds),
               COUNT(*) FILTER (WHERE outcome_1h_pips IS NOT NULL) AS n1h,
               AVG(outcome_1h_pips), COUNT(*) FILTER (WHERE outcome_1h_pips > 0),
               AVG(elapsed_1h_seconds),
               COUNT(*) FILTER (WHERE outcome_4h_pips IS NOT NULL) AS n4h,
               AVG(outcome_4h_pips), COUNT(*) FILTER (WHERE outcome_4h_pips > 0),
               AVG(elapsed_4h_seconds)
        FROM strategy_observations
        WHERE account_id = %s
        GROUP BY strategy_name, side, symbol
        ORDER BY strategy_name, side, symbol
    """, (int(account_id),)).fetchall()
    return [
        {
            "strategy": row[0], "side": row[1], "symbol": row[2], "signals": int(row[3]),
            "outcomes": {
                "15m": {"samples": int(row[4]), "average_spread_adjusted_pips": round(float(row[5]), 3) if row[5] is not None else None,
                        "positive_rate": round(int(row[6]) / int(row[4]), 4) if row[4] else None,
                        "average_elapsed_seconds": round(float(row[7]), 1) if row[7] is not None else None},
                "1h": {"samples": int(row[8]), "average_spread_adjusted_pips": round(float(row[9]), 3) if row[9] is not None else None,
                       "positive_rate": round(int(row[10]) / int(row[8]), 4) if row[8] else None,
                       "average_elapsed_seconds": round(float(row[11]), 1) if row[11] is not None else None},
                "4h": {"samples": int(row[12]), "average_spread_adjusted_pips": round(float(row[13]), 3) if row[13] is not None else None,
                       "positive_rate": round(int(row[14]) / int(row[12]), 4) if row[12] else None,
                       "average_elapsed_seconds": round(float(row[15]), 1) if row[15] is not None else None},
            },
        }
        for row in rows
    ]



def resolve_strategy_observations(conn, *, account_id, symbol, bid, ask, now=None):
    """Resolve first available quote at or after each minimum paper horizon.

    Symbols are scanned in rotation, so a 15m outcome may be sampled later than
    15m. Store actual elapsed seconds to make this delay visible. BUY exits at
    bid; SELL exits at ask. This is not broker-account PnL and never executes.
    """
    bid, ask = float(bid), float(ask)
    if bid <= 0 or ask < bid:
        raise ValueError("A valid bid/ask quote is required.")
    now = now or datetime.now(timezone.utc)
    clean_symbol = str(symbol).upper()
    horizons = (("15m", 900), ("1h", 3600), ("4h", 14400))
    resolved = {}
    for label, seconds in horizons:
        column = f"outcome_{label}_pips"
        stamp_column = f"resolved_{label}_at"
        elapsed_column = f"elapsed_{label}_seconds"
        rows = conn.execute(
            f"""SELECT id, side, reference_entry_price, pip_size
                FROM strategy_observations
                WHERE account_id = %s AND symbol = %s
                  AND observed_at <= %s - (%s * INTERVAL '1 second')
                  AND {column} IS NULL""",
            (int(account_id), clean_symbol, now, seconds),
        ).fetchall()
        count = 0
        for observation_id, side, entry, stored_pip_size in rows:
            # Old FX observations can use conventional FX pip size. Gold
            # must have broker pip precision stored; never infer it from price.
            row_pip_size = stored_pip_size
            if row_pip_size is None and clean_symbol != "XAUUSD":
                row_pip_size = 0.01 if "JPY" in clean_symbol else 0.0001
            if row_pip_size is None or float(row_pip_size) <= 0:
                continue
            exit_price = bid if side == "BUY" else ask
            signed_move = (exit_price - float(entry)) if side == "BUY" else (float(entry) - exit_price)
            pips = signed_move / float(row_pip_size)
            conn.execute(
                f"""UPDATE strategy_observations
                    SET {column} = %s, {stamp_column} = %s,
                        {elapsed_column} = EXTRACT(EPOCH FROM (%s - observed_at))
                    WHERE id = %s AND {column} IS NULL""",
                (pips, now, now, int(observation_id)),
            )
            count += 1
        resolved[label] = count
    conn.execute("""
        UPDATE strategy_observations
        SET outcome_status = 'RESOLVED'
        WHERE account_id = %s AND symbol = %s
          AND outcome_15m_pips IS NOT NULL
          AND outcome_1h_pips IS NOT NULL
          AND outcome_4h_pips IS NOT NULL
    """, (int(account_id), clean_symbol))
    return resolved
