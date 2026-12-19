"""Intrabar M1 opportunity selection and durable one-entry-per-candle gate.

This module evaluates a developing candle from live bid/ask snapshots. It is
intentionally separate from broker transport and order submission so it can be
shadow-tested before any execution path is connected.
"""
from __future__ import annotations

from math import isfinite


STRATEGY_VERSION = "m1-intrabar-direction-0.1"


def _positive(value, name):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be numeric")
    value = float(value)
    if not isfinite(value) or value <= 0:
        raise ValueError(f"{name} must be finite and positive")
    return value


def _epoch_seconds(value, name):
    stamp = _positive(value, name)
    return stamp / 1000.0 if stamp > 10_000_000_000 else stamp


def evaluate_intrabar_opportunity(
    *,
    symbol,
    candle,
    bid,
    ask,
    bid_received_at,
    ask_received_at,
    now_timestamp,
    pip_size,
    candle_now_timestamp=None,
    min_move_pips=0.8,
    max_spread_pips=1.8,
    min_move_to_spread=2.0,
    max_quote_age_seconds=3.0,
    min_candle_elapsed_seconds=2.0,
):
    """Choose at most one directional opportunity from a live M1 candle.

    The current bid is compared with the candle open. Positive displacement
    yields BUY; negative displacement yields SELL. This is an entry candidate,
    not a claim that every candle is tradable or profitable.
    """
    if not isinstance(symbol, str) or not symbol.strip():
        raise ValueError("symbol is required")
    if not isinstance(candle, dict):
        raise ValueError("a developing candle is required")
    if candle.get("complete") is not False:
        raise ValueError("only a developing, incomplete candle is eligible")

    open_price = _positive(candle.get("open"), "candle open")
    bid_value = _positive(bid, "bid")
    ask_value = _positive(ask, "ask")
    pip = _positive(pip_size, "pip size")
    now = _epoch_seconds(now_timestamp, "current timestamp")
    candle_now = _epoch_seconds(candle_now_timestamp, "candle clock timestamp") if candle_now_timestamp is not None else now
    bid_received = _epoch_seconds(bid_received_at, "bid receive timestamp")
    ask_received = _epoch_seconds(ask_received_at, "ask receive timestamp")
    min_move = _positive(min_move_pips, "minimum move") * pip
    max_spread = _positive(max_spread_pips, "maximum spread") * pip
    ratio = _positive(min_move_to_spread, "minimum move-to-spread ratio")
    max_age = _positive(max_quote_age_seconds, "maximum quote age")
    min_elapsed = _positive(min_candle_elapsed_seconds, "minimum candle elapsed")

    stamp = _epoch_seconds(candle.get("timestamp"), "candle timestamp")
    if abs(stamp - round(stamp / 60.0) * 60.0) > 0.001:
        raise ValueError("candle timestamp must be aligned to a UTC minute")
    elapsed = candle_now - stamp
    if elapsed < min_elapsed or elapsed >= 60:
        return _wait("Candle is outside the intrabar entry window.", elapsed_seconds=round(elapsed, 3))
    if bid_value > ask_value:
        raise ValueError("bid cannot exceed ask")

    bid_age, ask_age = now - bid_received, now - ask_received
    if min(bid_age, ask_age) < 0 or max(bid_age, ask_age) > max_age:
        return _wait("Bid/ask snapshot is stale or future-dated.",
                     bid_age_seconds=round(bid_age, 3), ask_age_seconds=round(ask_age, 3))

    spread = ask_value - bid_value
    spread_pips = spread / pip
    displacement = bid_value - open_price
    displacement_pips = displacement / pip
    common = {
        "strategy_version": STRATEGY_VERSION,
        "mode": "DEMO",
        "symbol": symbol.strip().upper(),
        "candle_timestamp": int(stamp),
        "observed_at_timestamp": round(candle_now, 3),
        "pip_size": pip,
        "candle_open": float(candle["open"]),
        "candle_high": float(candle["high"]),
        "candle_low": float(candle["low"]),
        "candle_close": float(candle["close"]),
        "candle_complete": candle.get("complete") is True,
        "elapsed_seconds": round(elapsed, 3),
        "displacement_pips": round(displacement_pips, 3),
        "spread_pips": round(spread_pips, 3),
        "bid_age_seconds": round(bid_age, 3),
        "ask_age_seconds": round(ask_age, 3),
        "research_only": True,
        "execution_enabled": False,
        "orders_submitted": False,
        "live_trading_enabled": False,
    }
    if spread_pips > max_spread_pips:
        return {**common, "signal": "WAIT", "reason": "Spread exceeds the intrabar cost ceiling."}
    if abs(displacement) < min_move:
        return {**common, "signal": "WAIT", "reason": "Price has not moved far enough from the candle open."}
    if abs(displacement) < spread * ratio:
        return {**common, "signal": "WAIT", "reason": "Movement is too small relative to spread."}

    side = "BUY" if displacement > 0 else "SELL"
    return {
        **common,
        "signal": side,
        "entry_reference": ask_value if side == "BUY" else bid_value,
        "reason": f"Developing M1 candle has moved {abs(displacement_pips):.2f} pips {side.lower()} from its open.",
    }


def _wait(reason, **extra):
    return {
        "strategy_version": STRATEGY_VERSION,
        "signal": "WAIT",
        "reason": reason,
        "research_only": True,
        "execution_enabled": False,
        "orders_submitted": False,
        "live_trading_enabled": False,
        **extra,
    }


def ensure_intrabar_entry_schema(conn):
    """Create the durable uniqueness gate; safe to call repeatedly."""
    conn.execute("""
        CREATE TABLE IF NOT EXISTS m1_intrabar_entry_claims (
            account_id BIGINT NOT NULL CHECK (account_id > 0),
            symbol TEXT NOT NULL,
            candle_timestamp BIGINT NOT NULL,
            strategy_version TEXT NOT NULL,
            claimed_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            outcome TEXT NOT NULL DEFAULT 'CLAIMED',
            PRIMARY KEY (account_id, symbol, candle_timestamp)
        )
    """)
    # Upgrade an older schema whose primary key included strategy_version.
    # The additional unique index guarantees one claim per physical candle.
    conn.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS m1_intrabar_entry_claims_one_per_candle
        ON m1_intrabar_entry_claims (account_id, symbol, candle_timestamp)
    """)


def reserve_one_entry_for_candle(conn, *, account_id, decision):
    """Atomically claim a candle before execution; never permits a second claim."""
    if isinstance(account_id, bool) or not isinstance(account_id, int) or account_id <= 0:
        raise ValueError("a verified positive DEMO account ID is required")
    if not isinstance(decision, dict) or decision.get("signal") not in {"BUY", "SELL"}:
        return False
    if (
        decision.get("mode") != "DEMO"
        or decision.get("research_only") is not True
        or decision.get("execution_enabled") is not False
        or decision.get("orders_submitted") is not False
        or decision.get("live_trading_enabled") is not False
    ):
        raise ValueError("only explicit non-live DEMO research candidates may reserve an entry claim")
    symbol = str(decision.get("symbol") or "").strip().upper()
    stamp = decision.get("candle_timestamp")
    version = str(decision.get("strategy_version") or STRATEGY_VERSION)
    if not symbol or isinstance(stamp, bool) or not isinstance(stamp, int) or stamp <= 0:
        raise ValueError("decision symbol and candle timestamp are required")
    row = conn.execute("""
        INSERT INTO m1_intrabar_entry_claims
            (account_id, symbol, candle_timestamp, strategy_version)
        VALUES (%s, %s, %s, %s)
        ON CONFLICT (account_id, symbol, candle_timestamp) DO NOTHING
        RETURNING account_id
    """, (account_id, symbol, stamp, version)).fetchone()
    return row is not None
