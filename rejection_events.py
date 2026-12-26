"""Append-only operational rejection journal with idempotent event identity."""
from __future__ import annotations
import json

REJECTION_STAGES = frozenset({
 "DATA_QUALITY","MARKET_DATA","STRATEGY","DIRECTION","COST","RISK","ACCOUNT",
 "EXECUTION_PRECHECK","BROKER","RECONCILIATION","EXPIRY","CANCEL","SYSTEM"
})

def ensure_rejection_event_schema(conn):
    conn.execute("""
      CREATE TABLE IF NOT EXISTS operational_rejection_events (
        id BIGSERIAL PRIMARY KEY, event_key TEXT NOT NULL UNIQUE,
        occurred_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        correlation_id TEXT, intent_id TEXT, account_id BIGINT, symbol TEXT,
        strategy_name TEXT, strategy_version TEXT, side TEXT,
        stage TEXT NOT NULL, reason_code TEXT NOT NULL, reason_detail TEXT,
        event_status TEXT NOT NULL DEFAULT 'REJECTED'
          CHECK(event_status IN ('REJECTED','BLOCKED','EXPIRED','INVALIDATED','FAILED')),
        source_component TEXT NOT NULL, context JSONB NOT NULL DEFAULT '{}'::jsonb,
        orders_submitted BOOLEAN DEFAULT FALSE
      )
    """)
    conn.execute("ALTER TABLE operational_rejection_events ALTER COLUMN orders_submitted DROP NOT NULL")
    conn.execute("CREATE INDEX IF NOT EXISTS rejection_events_time_idx ON operational_rejection_events(occurred_at DESC)")
    conn.execute("CREATE INDEX IF NOT EXISTS rejection_events_cell_idx ON operational_rejection_events(strategy_name,symbol,side,occurred_at DESC)")

def record_rejection_event(conn, *, event_key, stage, reason_code, source_component,
                           event_status="REJECTED", correlation_id=None, intent_id=None,
                           account_id=None, symbol=None, strategy_name=None,
                           strategy_version=None, side=None, reason_detail=None, context=None):
    if not event_key or stage not in REJECTION_STAGES or not reason_code or not source_component:
        raise ValueError("event identity, known stage, reason and source are required")
    if event_status not in {"REJECTED","BLOCKED","EXPIRED","INVALIDATED","FAILED"}:
        raise ValueError("invalid rejection event status")
    if side not in {None,"BUY","SELL"} or (context is not None and not isinstance(context,dict)):
        raise ValueError("invalid side or context")
    submitted = (context or {}).get("orders_submitted", False)
    if submitted is not None and not isinstance(submitted, bool):
        raise ValueError("orders_submitted must be true, false or unknown")
    cur=conn.execute("""
      INSERT INTO operational_rejection_events(event_key,correlation_id,intent_id,account_id,
        symbol,strategy_name,strategy_version,side,stage,reason_code,reason_detail,event_status,
        source_component,context,orders_submitted)
      VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb,%s)
      ON CONFLICT(event_key) DO NOTHING RETURNING id
    """,(event_key,correlation_id,intent_id,account_id,str(symbol).upper() if symbol else None,
         strategy_name,strategy_version,side,stage,reason_code,str(reason_detail or "")[:1000],
         event_status,source_component,json.dumps(context or {},sort_keys=True,default=str),submitted))
    row=cur.fetchone()
    return int(row[0]) if row else None

def daily_rejection_event_summary(conn, *, account_id=None, since=None):
    """Daily operational blocks/rejections, retaining exact reasons and send certainty."""
    rows = conn.execute("""
      SELECT (occurred_at AT TIME ZONE 'UTC')::date,
        strategy_name, symbol, side, stage, reason_code, event_status,
        orders_submitted, COUNT(*)
      FROM operational_rejection_events
      WHERE (%s IS NULL OR account_id=%s)
        AND (%s IS NULL OR occurred_at >= %s)
      GROUP BY (occurred_at AT TIME ZONE 'UTC')::date,
        strategy_name, symbol, side, stage, reason_code, event_status, orders_submitted
      ORDER BY 1,2,3,4,5,6,7,8
    """, (account_id, account_id, since, since)).fetchall()
    return [{
      "utc_day": r[0].isoformat() if hasattr(r[0], "isoformat") else str(r[0]),
      "strategy": r[1], "symbol": r[2], "side": r[3], "stage": r[4],
      "reason_code": r[5], "status": r[6], "orders_submitted": r[7],
      "count": int(r[8]),
    } for r in rows]


def rejection_event_summary(conn, *, since=None):
    rows=conn.execute("""
      SELECT stage,reason_code,event_status,source_component,orders_submitted,COUNT(*)
      FROM operational_rejection_events
      WHERE (%s IS NULL OR occurred_at >= %s)
      GROUP BY stage,reason_code,event_status,source_component,orders_submitted
      ORDER BY stage,reason_code,event_status,source_component
    """,(since,since)).fetchall()
    return [{"stage":r[0],"reason_code":r[1],"status":r[2],"source":r[3],"orders_submitted":r[4],"count":int(r[5])} for r in rows]
