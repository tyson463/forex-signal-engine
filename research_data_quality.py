"""Auditable quality checks for stored directional market observations.

This module is intentionally diagnostic: it never repairs prices, fills missing
candles, writes to the database, or submits broker orders.
"""
from __future__ import annotations

from datetime import datetime, timezone
from math import isfinite


def _number(value):
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and isfinite(float(value))
    )


def _timestamp(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)) and isfinite(float(value)):
        return float(value)
    if isinstance(value, datetime):
        dt = value if value.tzinfo else value.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    if isinstance(value, str):
        try:
            dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
            dt = dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
            return dt.timestamp()
        except ValueError:
            return None
    return None


def audit_observation_rows(rows, *, now_timestamp=None,
                           max_future_skew_seconds=5,
                           max_observation_lag_seconds=300):
    """Return accepted rows, exclusion reasons, and lag diagnostics.

    OHLC must be present in decision_context['candle']; this deliberately
    prevents old feature-only records from silently entering candle backtests.
    Observation lag is measured from candle open timestamp to observed_at.
    """
    if not isinstance(rows, (list, tuple)):
        raise ValueError("rows must be a list or tuple")
    if not _number(max_future_skew_seconds) or max_future_skew_seconds < 0:
        raise ValueError("max_future_skew_seconds must be non-negative")
    if (not _number(max_observation_lag_seconds)
            or max_observation_lag_seconds <= 0):
        raise ValueError("max_observation_lag_seconds must be positive")

    now = _timestamp(now_timestamp) if now_timestamp is not None else None
    if now_timestamp is not None and now is None:
        raise ValueError("now_timestamp must be a valid timestamp")

    accepted, excluded, lag_values = [], {}, []
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            raise ValueError("each row must be a mapping")
        reasons = []
        symbol = row.get("symbol")
        side = row.get("side")
        candle_ts = _timestamp(row.get("candle_timestamp"))
        observed_ts = _timestamp(row.get("observed_at"))
        context = row.get("decision_context")
        candle = context.get("candle") if isinstance(context, dict) else None

        if not symbol:
            reasons.append("missing_symbol")
        if side not in {"BUY", "SELL"}:
            reasons.append("invalid_side")
        if not row.get("strategy_version"):
            reasons.append("missing_strategy_version")
        if candle_ts is None or candle_ts <= 0:
            reasons.append("invalid_candle_timestamp")
        if observed_ts is None:
            reasons.append("invalid_observed_at")
        if not isinstance(candle, dict):
            reasons.append("missing_candle_ohlc")
        else:
            prices = [candle.get(key) for key in ("open", "high", "low", "close")]
            if not all(_number(value) and value > 0 for value in prices):
                reasons.append("invalid_ohlc_values")
            else:
                op, high, low, close = map(float, prices)
                if high < max(op, close, low) or low > min(op, close, high):
                    reasons.append("inconsistent_ohlc")
            if _timestamp(candle.get("timestamp")) != candle_ts:
                reasons.append("candle_timestamp_mismatch")

        spread = row.get("spread_price")
        pip_size = row.get("pip_size")
        bid, ask = row.get("bid"), row.get("ask")
        if not _number(spread) or spread < 0:
            reasons.append("invalid_spread")
        if not _number(pip_size) or pip_size <= 0:
            reasons.append("invalid_pip_size")
        if not _number(bid) or not _number(ask) or bid <= 0 or ask <= bid:
            reasons.append("invalid_bid_ask")
        elif _number(spread) and abs((ask - bid) - spread) > max(1e-10, spread * 0.05):
            reasons.append("spread_quote_mismatch")

        if candle_ts is not None and observed_ts is not None:
            lag = observed_ts - candle_ts
            lag_values.append(lag)
            if lag < -max_future_skew_seconds:
                reasons.append("observation_precedes_candle")
            elif lag > max_observation_lag_seconds:
                reasons.append("stale_observation")
        if now is not None and candle_ts is not None and candle_ts > now + max_future_skew_seconds:
            reasons.append("future_candle")

        if reasons:
            for reason in sorted(set(reasons)):
                excluded[reason] = excluded.get(reason, 0) + 1
        else:
            accepted.append({**row, "observation_lag_seconds": lag})

    lag_values.sort()
    lag_count = len(lag_values)
    lag_summary = {
        "count": lag_count,
        "median_seconds": (
            lag_values[lag_count // 2] if lag_count else None
        ),
        "max_seconds": max(lag_values) if lag_count else None,
        "over_60_seconds": sum(value > 60 for value in lag_values),
        "over_180_seconds": sum(value > 180 for value in lag_values),
        "over_300_seconds": sum(value > 300 for value in lag_values),
    }
    return {
        "input_count": len(rows),
        "accepted_count": len(accepted),
        "excluded_count": len(rows) - len(accepted),
        "excluded_by_reason": excluded,
        "observation_lag": lag_summary,
        "rows": accepted,
        "research_only": True,
        "orders_submitted": False,
    }


def audit_timestamp_gaps(rows, *, expected_interval_seconds=60):
    """Summarize gaps between distinct timestamps without inventing candles."""
    if (isinstance(expected_interval_seconds, bool)
            or not isinstance(expected_interval_seconds, int)
            or expected_interval_seconds <= 0):
        raise ValueError("expected_interval_seconds must be a positive integer")
    by_symbol = {}
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("each row must be a mapping")
        symbol = row.get("symbol")
        ts = _timestamp(row.get("candle_timestamp"))
        if not symbol or ts is None or ts <= 0:
            continue
        by_symbol.setdefault(str(symbol).upper(), set()).add(int(ts))

    report = {}
    for symbol, timestamps in sorted(by_symbol.items()):
        ordered = sorted(timestamps)
        gaps = [b - a for a, b in zip(ordered, ordered[1:])]
        report[symbol] = {
            "distinct_timestamps": len(ordered),
            "interval_count": len(gaps),
            "exact_expected_intervals": sum(g == expected_interval_seconds for g in gaps),
            "short_intervals": sum(g < expected_interval_seconds for g in gaps),
            "missing_interval_gaps": sum(g > expected_interval_seconds for g in gaps),
            "largest_gap_seconds": max(gaps) if gaps else None,
        }
    return {
        "symbols": report,
        "research_only": True,
        "orders_submitted": False,
    }
