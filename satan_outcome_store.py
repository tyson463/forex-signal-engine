"""Durable, identity-preserving outcomes for the three SATAN research strategies."""
from __future__ import annotations
import json

SATAN_STRATEGIES = frozenset({
    "satan_displacement_retest",
    "satan_failed_break_reclaim",
    "satan_trend_acceleration",
})

def ensure_satan_outcome_schema(conn):
    conn.execute("""
        CREATE TABLE IF NOT EXISTS satan_family_outcomes (
            id BIGSERIAL PRIMARY KEY,
            account_id BIGINT NOT NULL,
            strategy_name TEXT NOT NULL CHECK (strategy_name IN (
                'satan_displacement_retest','satan_failed_break_reclaim','satan_trend_acceleration'
            )),
            strategy_version TEXT NOT NULL,
            symbol TEXT NOT NULL,
            timeframe TEXT NOT NULL,
            side TEXT NOT NULL CHECK (side IN ('BUY','SELL')),
            regime TEXT NOT NULL,
            entry_timestamp BIGINT NOT NULL,
            entry_price DOUBLE PRECISION NOT NULL,
            exit_timestamp BIGINT,
            exit_price DOUBLE PRECISION,
            exit_profile TEXT NOT NULL,
            gross_pips DOUBLE PRECISION,
            spread_cost_pips DOUBLE PRECISION,
            commission_cost_pips DOUBLE PRECISION,
            slippage_cost_pips DOUBLE PRECISION,
            financing_cost_pips DOUBLE PRECISION,
            net_pips DOUBLE PRECISION,
            entry_context JSONB NOT NULL DEFAULT '{}'::jsonb,
            outcome_status TEXT NOT NULL DEFAULT 'PENDING'
                CHECK (outcome_status IN ('PENDING','RESOLVED','INVALID')),
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            UNIQUE(account_id,strategy_name,strategy_version,symbol,timeframe,side,entry_timestamp,exit_profile)
        )
    """)
    conn.execute("ALTER TABLE satan_family_outcomes ALTER COLUMN spread_cost_pips DROP NOT NULL")
    conn.execute("ALTER TABLE satan_family_outcomes ALTER COLUMN commission_cost_pips DROP NOT NULL")
    conn.execute("ALTER TABLE satan_family_outcomes ALTER COLUMN slippage_cost_pips DROP NOT NULL")
    conn.execute("ALTER TABLE satan_family_outcomes ALTER COLUMN financing_cost_pips DROP NOT NULL")
    conn.execute("CREATE INDEX IF NOT EXISTS satan_family_outcomes_lookup_idx ON satan_family_outcomes(account_id,symbol,strategy_name,entry_timestamp DESC)")

def record_satan_outcome(conn, *, account_id, strategy_name, strategy_version,
                         symbol, timeframe, side, regime, entry_timestamp,
                         entry_price, exit_profile, entry_context,
                         spread_cost_pips, commission_cost_pips=None,
                         slippage_cost_pips=None, financing_cost_pips=None,
                         exit_timestamp=None, exit_price=None, gross_pips=None):
    if strategy_name not in SATAN_STRATEGIES:
        raise ValueError("unknown SATAN strategy identity")
    if side not in {"BUY","SELL"} or not all([strategy_version,symbol,timeframe,regime,exit_profile]):
        raise ValueError("complete strategy, market and exit identity is required")
    if not isinstance(entry_context, dict):
        raise ValueError("entry_context must be a mapping")
    costs = [spread_cost_pips, commission_cost_pips, slippage_cost_pips, financing_cost_pips]
    if any(v is not None and (isinstance(v,bool) or not isinstance(v,(int,float)) or v < 0) for v in costs):
        raise ValueError("known costs must be non-negative numbers")
    if gross_pips is not None and (isinstance(gross_pips,bool) or not isinstance(gross_pips,(int,float))):
        raise ValueError("gross_pips must be numeric")
    resolved = gross_pips is not None and exit_timestamp is not None
    costs_complete = all(v is not None for v in costs)
    net = float(gross_pips)-sum(float(v) for v in costs) if resolved and costs_complete else None
    cur = conn.execute("""
        INSERT INTO satan_family_outcomes (
          account_id,strategy_name,strategy_version,symbol,timeframe,side,regime,
          entry_timestamp,entry_price,exit_timestamp,exit_price,exit_profile,
          gross_pips,spread_cost_pips,commission_cost_pips,slippage_cost_pips,
          financing_cost_pips,net_pips,entry_context,outcome_status
        ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb,%s)
        ON CONFLICT(account_id,strategy_name,strategy_version,symbol,timeframe,side,entry_timestamp,exit_profile)
        DO UPDATE SET exit_timestamp=EXCLUDED.exit_timestamp, exit_price=EXCLUDED.exit_price,
          gross_pips=EXCLUDED.gross_pips, spread_cost_pips=EXCLUDED.spread_cost_pips,
          commission_cost_pips=EXCLUDED.commission_cost_pips, slippage_cost_pips=EXCLUDED.slippage_cost_pips,
          financing_cost_pips=EXCLUDED.financing_cost_pips, net_pips=EXCLUDED.net_pips,
          outcome_status=EXCLUDED.outcome_status, updated_at=NOW()
        RETURNING id
    """, (int(account_id),strategy_name,strategy_version,str(symbol).upper(),timeframe,side,regime,
          int(entry_timestamp),float(entry_price),exit_timestamp,exit_price,exit_profile,gross_pips,
          *[float(v) if v is not None else None for v in costs],net,json.dumps(entry_context,sort_keys=True),
          "RESOLVED" if resolved else "PENDING"))
    row = cur.fetchone()
    return int(row[0]) if row else None

def satan_outcome_summary(conn, *, account_id):
    rows=conn.execute("""
      SELECT strategy_name,symbol,side,regime,exit_profile,COUNT(*),
        COUNT(*) FILTER(WHERE outcome_status='RESOLVED'),
        AVG(net_pips) FILTER(WHERE outcome_status='RESOLVED'),
        SUM(net_pips) FILTER(WHERE outcome_status='RESOLVED'),
        COUNT(*) FILTER(WHERE net_pips>0),COUNT(*) FILTER(WHERE net_pips<0)
      FROM satan_family_outcomes WHERE account_id=%s
      GROUP BY strategy_name,symbol,side,regime,exit_profile
      ORDER BY strategy_name,symbol,side,regime,exit_profile
    """,(int(account_id),)).fetchall()
    return [{"strategy":r[0],"symbol":r[1],"side":r[2],"regime":r[3],"exit_profile":r[4],
      "observations":int(r[5]),"resolved":int(r[6]),"average_net_pips":float(r[7]) if r[7] is not None else None,
      "total_net_pips":float(r[8]) if r[8] is not None else None,"wins":int(r[9]),"losses":int(r[10])} for r in rows]
