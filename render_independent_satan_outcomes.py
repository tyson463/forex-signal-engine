"""Idempotent persistence for Render-isolated independent M15 SATAN research outcomes.

This table is deliberately separate from broker/account SATAN outcomes. It stores
simulated research outcomes, never broker executions or all-in net P&L.
"""
from __future__ import annotations

import json

SATAN_STRATEGIES = frozenset({
    "satan_displacement_retest",
    "satan_trend_acceleration",
    "satan_failed_break_reclaim",
})


def ensure_render_satan_outcome_schema(conn):
    conn.execute("""
        CREATE TABLE IF NOT EXISTS render_independent_satan_outcomes (
            id BIGSERIAL PRIMARY KEY,
            job_id TEXT NOT NULL,
            strategy_name TEXT NOT NULL CHECK (strategy_name IN (
                'satan_displacement_retest','satan_trend_acceleration',
                'satan_failed_break_reclaim'
            )),
            strategy_version TEXT NOT NULL,
            symbol TEXT NOT NULL,
            timeframe TEXT NOT NULL,
            side TEXT NOT NULL CHECK (side IN ('BUY','SELL')),
            regime TEXT NOT NULL,
            entry_timestamp BIGINT NOT NULL,
            entry_price DOUBLE PRECISION NOT NULL,
            exit_timestamp BIGINT NOT NULL,
            exit_price DOUBLE PRECISION,
            exit_profile TEXT NOT NULL,
            gross_pips DOUBLE PRECISION NOT NULL,
            spread_cost_pips DOUBLE PRECISION,
            commission_cost_pips DOUBLE PRECISION,
            slippage_cost_pips DOUBLE PRECISION,
            financing_cost_pips DOUBLE PRECISION,
            spread_proxy_net_pips DOUBLE PRECISION,
            all_in_net_pips DOUBLE PRECISION,
            net_r DOUBLE PRECISION,
            independence_group TEXT,
            entry_context JSONB NOT NULL DEFAULT '{}'::jsonb,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            UNIQUE(job_id,strategy_name,strategy_version,symbol,timeframe,side,entry_timestamp,exit_profile)
        )
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS render_independent_satan_outcomes_pair_lookup_idx
        ON render_independent_satan_outcomes(symbol,strategy_name,side,regime,entry_timestamp DESC)
    """)


def _row(job_id, trade):
    strategy = trade.get("strategy")
    if strategy not in SATAN_STRATEGIES:
        return None
    required = ("strategy_version", "symbol", "timeframe", "direction", "regime",
                "entry_timestamp", "entry_price", "exit_timestamp", "exit_profile",
                "gross_pips")
    missing = [field for field in required if trade.get(field) is None]
    if missing:
        raise ValueError("SATAN outcome missing required fields: " + ",".join(missing))
    gross = float(trade["gross_pips"])
    spread = trade.get("costs_pips")
    spread = float(spread) if spread is not None else None
    return (
        str(job_id), strategy, str(trade["strategy_version"]), str(trade["symbol"]).upper(),
        str(trade["timeframe"]), str(trade["direction"]), str(trade["regime"]),
        int(trade["entry_timestamp"]), float(trade["entry_price"]),
        int(trade["exit_timestamp"]), float(trade["exit_price"]) if trade.get("exit_price") is not None else None,
        str(trade["exit_profile"]), gross, spread, None, None, None,
        gross - spread if spread is not None else None, None,
        float(trade["net_r"]) if trade.get("net_r") is not None else None,
        str(trade.get("independence_group") or ""),
        json.dumps(trade.get("market_context") or {}, sort_keys=True, allow_nan=False),
    )


def persist_render_independent_satan_outcomes(conn, *, job_id, trades):
    rows = [row for trade in trades if (row := _row(job_id, trade)) is not None]
    if not rows:
        return 0
    with conn.cursor() as cursor:
        cursor.executemany("""
        INSERT INTO render_independent_satan_outcomes (
            job_id,strategy_name,strategy_version,symbol,timeframe,side,regime,
            entry_timestamp,entry_price,exit_timestamp,exit_price,exit_profile,
            gross_pips,spread_cost_pips,commission_cost_pips,slippage_cost_pips,
            financing_cost_pips,spread_proxy_net_pips,all_in_net_pips,net_r,
            independence_group,entry_context
        ) VALUES (
            %s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb
        )
        ON CONFLICT(job_id,strategy_name,strategy_version,symbol,timeframe,side,entry_timestamp,exit_profile)
        DO UPDATE SET exit_timestamp=EXCLUDED.exit_timestamp, exit_price=EXCLUDED.exit_price,
            gross_pips=EXCLUDED.gross_pips, spread_cost_pips=EXCLUDED.spread_cost_pips,
            spread_proxy_net_pips=EXCLUDED.spread_proxy_net_pips, net_r=EXCLUDED.net_r,
            independence_group=EXCLUDED.independence_group, entry_context=EXCLUDED.entry_context
        """, rows)
    return len(rows)


def summarize_render_independent_satan_outcomes(conn, *, job_id):
    rows = conn.execute("""
        SELECT strategy_name,symbol,side,regime,exit_profile,
               COUNT(*),COUNT(*) FILTER (WHERE spread_proxy_net_pips>0),
               COUNT(*) FILTER (WHERE spread_proxy_net_pips<0),
               AVG(spread_proxy_net_pips),SUM(spread_proxy_net_pips),
               COUNT(DISTINCT independence_group)
        FROM render_independent_satan_outcomes WHERE job_id=%s
        GROUP BY strategy_name,symbol,side,regime,exit_profile
        ORDER BY strategy_name,symbol,side,regime,exit_profile
    """, (str(job_id),)).fetchall()
    return [{
        "strategy": row[0], "symbol": row[1], "direction": row[2],
        "regime": row[3], "exit_profile": row[4], "observations": int(row[5]),
        "wins_spread_proxy": int(row[6]), "losses_spread_proxy": int(row[7]),
        "average_spread_proxy_net_pips": float(row[8]) if row[8] is not None else None,
        "total_spread_proxy_net_pips": float(row[9]) if row[9] is not None else None,
        "independent_groups": int(row[10]),
        "commission": "UNKNOWN", "actual_slippage": "UNKNOWN",
        "financing_swap": "UNKNOWN", "all_in_net_pips": None,
    } for row in rows]
