"""Bounded, read-only pagination and quality checks for cTrader research candles.

History is paged backwards in one authenticated batch per page. Every pair has
its own UTC cursor; overlapping bars are de-duplicated and real market gaps
remain explicit. No synthetic candles or broker orders are created.
"""
from __future__ import annotations

from datetime import datetime, timezone
from math import isfinite

from ctrader_auth import CTraderAuthError
from ctrader_historical_data import fetch_demo_historical_candles_batch
from ctrader_trendbars import PERIOD_SECONDS


def _positive_int(value, label, maximum=None):
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{label} must be a positive integer")
    if maximum is not None and value > maximum:
        raise ValueError(f"{label} must not exceed {maximum}")
    return value


def split_contiguous_segments(candles, *, period_seconds):
    """Split sorted candles at real timestamp gaps; never synthesize missing bars."""
    _positive_int(period_seconds, "period_seconds")
    rows = sorted(candles, key=lambda row: int(row["timestamp"]))
    segments = []
    current = []
    previous = None
    for candle in rows:
        timestamp = int(candle["timestamp"])
        if previous is not None and timestamp <= previous:
            raise ValueError("candles must have unique increasing timestamps")
        if previous is not None and timestamp - previous != period_seconds:
            if current:
                segments.append(current)
            current = []
        current.append(candle)
        previous = timestamp
    if current:
        segments.append(current)
    return segments


def fetch_demo_research_history(
    *, client_id, client_secret, access_token, account_id, symbols,
    period="M1", count=500, pages=8, timeout=25.0,
    authorized_accounts=None, end_timestamp_ms=None, fetch_page=None,
    page_checkpoint=None, page_persist=None, resume_state=None,
):
    """Fetch bounded historical pages for each symbol on the verified DEMO API.

    The callback seam permits deterministic tests. Production defaults to the
    existing read-only cTrader batch fetcher. Per-symbol cursors allow different
    pairs to exhaust history independently while sharing each authenticated
    connection and symbol catalogue request.
    """
    if period not in PERIOD_SECONDS:
        raise ValueError("unsupported research timeframe")
    _positive_int(count, "count", 500)
    if count < 200:
        raise ValueError("count must be at least 200")
    _positive_int(pages, "pages", 30)
    if not isinstance(symbols, (list, tuple)) or not symbols:
        raise ValueError("symbols must be a non-empty list or tuple")
    normalized = [str(symbol).strip().upper() for symbol in symbols]
    if any(not symbol for symbol in normalized) or len(set(normalized)) != len(normalized):
        raise ValueError("symbols must be non-empty and unique")
    if end_timestamp_ms is None:
        end_timestamp_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
    _positive_int(end_timestamp_ms, "end_timestamp_ms")

    fetcher = fetch_page or fetch_demo_historical_candles_batch
    active = set(normalized)
    cursors = {symbol: end_timestamp_ms for symbol in normalized}
    by_timestamp = {symbol: {} for symbol in normalized}
    page_counts = {symbol: 0 for symbol in normalized}
    errors = {symbol: [] for symbol in normalized}
    symbol_metadata = {symbol: {} for symbol in normalized}
    quality = {symbol: {
        "received_candle_observations": 0,
        "duplicate_timestamp_observations": 0,
        "invalid_timestamp_count": 0,
        "incomplete_candle_count": 0,
        "invalid_ohlc_count": 0,
        "timestamp_alignment_violation_count": 0,
    } for symbol in normalized}
    if resume_state is not None:
        if not isinstance(resume_state, dict):
            raise ValueError("resume_state must be a mapping")
        for symbol in normalized:
            saved = resume_state.get(symbol)
            if not isinstance(saved, dict):
                continue
            saved_candles = saved.get("candles", [])
            if not isinstance(saved_candles, list):
                raise ValueError(f"invalid durable candle checkpoint for {symbol}")
            for candle in saved_candles:
                if not isinstance(candle, dict):
                    raise ValueError(f"invalid durable candle row for {symbol}")
                timestamp = candle.get("timestamp")
                if isinstance(timestamp, bool) or not isinstance(timestamp, int) or timestamp <= 0:
                    raise ValueError(f"invalid durable candle timestamp for {symbol}")
                by_timestamp[symbol][timestamp] = candle
            saved_cursor = saved.get("cursor")
            if saved_cursor is not None:
                if isinstance(saved_cursor, bool) or not isinstance(saved_cursor, int) or saved_cursor <= 0:
                    raise ValueError(f"invalid durable cursor for {symbol}")
                cursors[symbol] = min(end_timestamp_ms, saved_cursor)
            saved_pages = saved.get("pages_fetched", 0)
            if isinstance(saved_pages, bool) or not isinstance(saved_pages, int) or saved_pages < 0:
                raise ValueError(f"invalid durable page count for {symbol}")
            page_counts[symbol] = saved_pages
            metadata = saved.get("metadata", {})
            if not isinstance(metadata, dict):
                raise ValueError(f"invalid durable symbol metadata for {symbol}")
            quality[symbol].update(metadata.pop("_data_quality", {}))
            symbol_metadata[symbol].update(metadata)
            if saved.get("complete") is True:
                active.discard(symbol)

    while active:
        active = {symbol for symbol in active if page_counts[symbol] < pages}
        if not active:
            break
        page_cursors = {symbol: cursors[symbol] for symbol in active}
        try:
            page_result = fetcher(
                client_id=client_id, client_secret=client_secret,
                access_token=access_token, account_id=account_id,
                symbols=sorted(active), period=period, count=count,
                timeout=timeout, authorized_accounts=authorized_accounts,
                to_timestamp_ms=page_cursors,
            )
        except Exception as exc:
            reason = f"{type(exc).__name__}: {str(exc)[:160]}"
            for symbol in active:
                errors[symbol].append(reason)
            break

        for symbol in tuple(active):
            item = page_result.get(symbol) if isinstance(page_result, dict) else None
            if not isinstance(item, dict) or item.get("error"):
                errors[symbol].append(
                    str((item or {}).get("error", "missing symbol history"))[:180]
                )
                active.remove(symbol)
                continue
            if (item.get("mode") != "DEMO" or item.get("read_only") is not True
                    or item.get("orders_submitted") is not False):
                raise CTraderAuthError("Historical page did not prove DEMO read-only status.")
            candles = item.get("candles")
            if not isinstance(candles, list) or not candles:
                active.remove(symbol)
                if page_persist is not None:
                    page_persist(
                        symbol, page_counts[symbol], cursors[symbol],
                        [by_timestamp[symbol][key] for key in sorted(by_timestamp[symbol])],
                        {**symbol_metadata[symbol], "_data_quality": dict(quality[symbol])}, complete=True,
                    )
                continue

            page_counts[symbol] += 1
            for key in ("symbol_id", "digits"):
                value = item.get(key)
                if isinstance(value, int) and not isinstance(value, bool) and value > 0:
                    prior = symbol_metadata[symbol].get(key)
                    if prior is not None and prior != value:
                        raise ValueError(f"broker {key} changed between pages for {symbol}")
                    symbol_metadata[symbol][key] = value
            valid_page_timestamps = []
            for candle in candles:
                quality[symbol]["received_candle_observations"] += 1
                if not isinstance(candle, dict):
                    quality[symbol]["invalid_timestamp_count"] += 1
                    continue
                timestamp = candle.get("timestamp")
                if isinstance(timestamp, bool) or not isinstance(timestamp, int) or timestamp <= 0:
                    quality[symbol]["invalid_timestamp_count"] += 1
                    continue
                if candle.get("complete") is not True:
                    quality[symbol]["incomplete_candle_count"] += 1
                    continue
                if timestamp % PERIOD_SECONDS[period] != 0:
                    quality[symbol]["timestamp_alignment_violation_count"] += 1
                    continue
                prices = [candle.get(key) for key in ("open", "high", "low", "close")]
                if any(isinstance(value, bool) or not isinstance(value, (int, float))
                       or not isfinite(value) or value <= 0 for value in prices):
                    quality[symbol]["invalid_ohlc_count"] += 1
                    continue
                open_price, high, low, close = prices
                if high < max(open_price, close, low) or low > min(open_price, close, high):
                    quality[symbol]["invalid_ohlc_count"] += 1
                    continue
                valid_page_timestamps.append(timestamp)
                if timestamp in by_timestamp[symbol]:
                    quality[symbol]["duplicate_timestamp_observations"] += 1
                by_timestamp[symbol][timestamp] = candle

            if not valid_page_timestamps:
                errors[symbol].append("page contained no valid complete OHLC candles")
                active.remove(symbol)
                if page_persist is not None:
                    page_persist(
                        symbol, page_counts[symbol], cursors[symbol],
                        [by_timestamp[symbol][key] for key in sorted(by_timestamp[symbol])],
                        {**symbol_metadata[symbol], "_data_quality": dict(quality[symbol])}, complete=True,
                    )
                continue
            earliest = min(valid_page_timestamps)
            next_cursor = earliest * 1000 - 1
            if next_cursor >= cursors[symbol]:
                raise ValueError(f"historical cursor failed to move backwards for {symbol}")
            cursors[symbol] = next_cursor
            if page_persist is not None:
                page_persist(
                    symbol, page_counts[symbol], cursors[symbol],
                    [by_timestamp[symbol][key] for key in sorted(by_timestamp[symbol])],
                    {**symbol_metadata[symbol], "_data_quality": dict(quality[symbol])}, complete=False,
                )
            if page_checkpoint is not None:
                page_checkpoint(symbol, page_counts[symbol], cursors[symbol])
            # cTrader hasMore only describes the requested time window; it can
            # be false even when an earlier cursor can retrieve older bars. Continue
            # backwards until an empty page, the page budget, or the cursor guard.

    output = {}
    for symbol in normalized:
        candles = [by_timestamp[symbol][key] for key in sorted(by_timestamp[symbol])]
        segments = split_contiguous_segments(
            candles, period_seconds=PERIOD_SECONDS[period],
        )
        gaps = max(0, len(segments) - 1)
        timestamps = sorted(by_timestamp[symbol])
        expected_bar_count = (
            (timestamps[-1] - timestamps[0]) // PERIOD_SECONDS[period] + 1
            if timestamps else 0
        )
        observed_bar_count = len(timestamps)
        missing_bar_count = max(0, expected_bar_count - observed_bar_count)
        output[symbol] = {
            "symbol": symbol, "timeframe": period,
            **symbol_metadata[symbol],
            "requested_page_size": count, "pages_fetched": page_counts[symbol],
            "candle_count": len(candles), "candles": candles,
            "segments": segments,
            "segment_lengths": [len(segment) for segment in segments],
            "gap_count": gaps, "contiguous": bool(candles) and gaps == 0,
            "expected_bar_count": expected_bar_count,
            "observed_bar_count": observed_bar_count,
            "missing_bar_count": missing_bar_count,
            "coverage_ratio": round(observed_bar_count / expected_bar_count, 6) if expected_bar_count else 0.0,
            "data_quality": dict(quality[symbol]),
            "errors": errors[symbol],
            "mode": "DEMO", "read_only": True,
            "research_only": True, "orders_submitted": False,
        }
    return {
        "history": output, "period_seconds": PERIOD_SECONDS[period],
        "research_only": True, "execution_enabled": False,
        "orders_submitted": False,
    }
