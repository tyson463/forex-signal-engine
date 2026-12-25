"""Idempotent persistence for broker-reported cTrader DEMO deal evidence.

Amounts are retained in broker minor units with their broker-reported precision.
Missing optional fields remain NULL; this store does not infer zero costs.
"""
from __future__ import annotations

import json
from decimal import Decimal


def _has_field(message, name: str) -> bool:
    try:
        return bool(message.HasField(name))
    except (AttributeError, ValueError):
        return getattr(message, name, None) is not None


def _optional_int(message, name: str):
    if not _has_field(message, name):
        return None
    value = getattr(message, name, None)
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError(f"invalid_{name}")
    return int(value)


def _optional_decimal_minor(message, name: str, digits_name: str):
    if not _has_field(message, name):
        return None
    raw = _optional_int(message, name)
    digits = _optional_int(message, digits_name)
    if raw is None or digits is None or not 0 <= digits <= 12:
        return None
    return str(Decimal(raw) / (Decimal(10) ** digits))


def ensure_broker_deal_audit_schema(conn):
    conn.execute("""
        CREATE TABLE IF NOT EXISTS ctrader_broker_deal_audit (
            account_id BIGINT NOT NULL,
            deal_id BIGINT NOT NULL,
            position_id BIGINT,
            order_id BIGINT,
            symbol_id BIGINT,
            execution_timestamp BIGINT,
            deal_status INTEGER,
            trade_side INTEGER,
            volume BIGINT,
            filled_volume BIGINT,
            execution_price DOUBLE PRECISION,
            money_digits INTEGER,
            commission_minor_units BIGINT,
            commission_account_amount NUMERIC,
            close_gross_profit_minor_units BIGINT,
            close_swap_minor_units BIGINT,
            close_commission_minor_units BIGINT,
            pnl_conversion_fee_minor_units BIGINT,
            close_money_digits INTEGER,
            raw_json JSONB NOT NULL,
            imported_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            PRIMARY KEY (account_id, deal_id)
        )
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS ctrader_broker_deal_position_idx
        ON ctrader_broker_deal_audit(account_id, position_id, execution_timestamp)
    """)


def persist_broker_deals(conn, *, account_id: int, deals) -> dict:
    """Upsert raw broker deal evidence; duplicate imports never duplicate deals."""
    if isinstance(account_id, bool) or not isinstance(account_id, int) or account_id <= 0:
        raise ValueError("a positive broker account ID is required")
    from google.protobuf.json_format import MessageToDict

    seen = set()
    rows = []
    for deal in deals or ():
        deal_id = _optional_int(deal, "dealId")
        if deal_id is None or deal_id <= 0 or deal_id in seen:
            raise ValueError("broker deal IDs must be present, positive and unique")
        seen.add(deal_id)
        detail = getattr(deal, "closePositionDetail", None) if _has_field(deal, "closePositionDetail") else None
        raw = MessageToDict(deal, preserving_proto_field_name=True)
        rows.append((
            account_id, deal_id,
            (_optional_int(detail, "positionId") or _optional_int(deal, "positionId")) if detail is not None else _optional_int(deal, "positionId"),
            _optional_int(deal, "orderId"), _optional_int(deal, "symbolId"),
            _optional_int(deal, "executionTimestamp"), _optional_int(deal, "dealStatus"),
            _optional_int(deal, "tradeSide"), _optional_int(deal, "volume"),
            _optional_int(deal, "filledVolume"),
            float(getattr(deal, "executionPrice")) if _has_field(deal, "executionPrice") else None,
            _optional_int(deal, "moneyDigits"),
            _optional_int(deal, "commission"),
            _optional_decimal_minor(deal, "commission", "moneyDigits"),
            _optional_int(detail, "grossProfit") if detail is not None else None,
            _optional_int(detail, "swap") if detail is not None else None,
            _optional_int(detail, "commission") if detail is not None else None,
            _optional_int(detail, "pnlConversionFee") if detail is not None else None,
            _optional_int(detail, "moneyDigits") if detail is not None else None,
            json.dumps(raw, sort_keys=True, separators=(",", ":")),
        ))
    if rows:
        with conn.cursor() as cursor:
            cursor.executemany("""
            INSERT INTO ctrader_broker_deal_audit (
                account_id,deal_id,position_id,order_id,symbol_id,execution_timestamp,
                deal_status,trade_side,volume,filled_volume,execution_price,money_digits,
                commission_minor_units,commission_account_amount,close_gross_profit_minor_units,
                close_swap_minor_units,close_commission_minor_units,pnl_conversion_fee_minor_units,
                close_money_digits,raw_json
            ) VALUES (
                %s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb
            )
            ON CONFLICT (account_id,deal_id) DO UPDATE SET
                position_id=EXCLUDED.position_id, order_id=EXCLUDED.order_id,
                symbol_id=EXCLUDED.symbol_id, execution_timestamp=EXCLUDED.execution_timestamp,
                deal_status=EXCLUDED.deal_status, trade_side=EXCLUDED.trade_side,
                volume=EXCLUDED.volume, filled_volume=EXCLUDED.filled_volume,
                execution_price=EXCLUDED.execution_price, money_digits=EXCLUDED.money_digits,
                commission_minor_units=EXCLUDED.commission_minor_units,
                commission_account_amount=EXCLUDED.commission_account_amount,
                close_gross_profit_minor_units=EXCLUDED.close_gross_profit_minor_units,
                close_swap_minor_units=EXCLUDED.close_swap_minor_units,
                close_commission_minor_units=EXCLUDED.close_commission_minor_units,
                pnl_conversion_fee_minor_units=EXCLUDED.pnl_conversion_fee_minor_units,
                close_money_digits=EXCLUDED.close_money_digits,
                raw_json=EXCLUDED.raw_json, imported_at=NOW()
            """, rows)
    return {"received": len(rows), "unique_deal_ids": len(seen), "idempotent": True}


def broker_deal_evidence_summary(conn, *, account_id: int, from_timestamp: int, to_timestamp: int):
    row = conn.execute("""
        SELECT COUNT(*),
               COUNT(*) FILTER (WHERE deal_status IN (2,3)),
               COUNT(*) FILTER (WHERE deal_status IN (2,3) AND commission_minor_units IS NOT NULL),
               COUNT(*) FILTER (WHERE close_swap_minor_units IS NOT NULL),
               COUNT(*) FILTER (WHERE close_gross_profit_minor_units IS NOT NULL),
               COUNT(*) FILTER (WHERE execution_price IS NOT NULL),
               COUNT(*) FILTER (WHERE position_id IS NOT NULL)
        FROM ctrader_broker_deal_audit
        WHERE account_id=%s AND execution_timestamp >= %s AND execution_timestamp <= %s
    """, (account_id, from_timestamp, to_timestamp)).fetchone()
    total, executed, commission, swap, gross, price, positioned = (int(v or 0) for v in row)
    return {
        "account_id": account_id, "from_timestamp": from_timestamp, "to_timestamp": to_timestamp,
        "persisted_deals": total, "executed_deals": executed, "deals_with_commission_field": commission,
        "close_deals_with_swap_field": swap, "close_deals_with_gross_profit": gross,
        "deals_with_execution_price": price, "deals_with_position_id": positioned,
        "missing_commission_field": executed - commission,
        "evidence_only": True, "net_profit_certified": False,
        "slippage_evidence": "requires timestamped pre-trade executable quote",
        "spread_evidence": "requires bid/ask quote at execution and exit",
    }
