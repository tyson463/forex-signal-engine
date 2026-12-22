"""Bounded orchestration for read-only cTrader historical BID/ASK tick pages.

The transport adapter supplies one decoded page at a time. This module owns
seven-day windowing, hasMore pagination, progress checks, and overlap removal.
It never creates orders or touches execution state.
"""
from __future__ import annotations

from ctrader_tick_data import (
    MAX_TICK_WINDOW_MS,
    next_tick_page_to_timestamp,
)


def collect_historical_quote_ticks(
    fetch_page, *, account_id: int, symbol_id: int,
    from_timestamp_ms: int, to_timestamp_ms: int,
    max_pages_per_quote_window: int = 12,
):
    """Collect BID and ASK ticks through a caller-provided read-only page adapter.

    fetch_page(account_id, symbol_id, quote_type, from_ms, to_ms) must return
    {"ticks": decoded_ticks, "has_more": bool}. The cursor is inclusive, so
    overlapping boundary ticks are deduplicated by quote type and timestamp.
    """
    for name, value in (
        ("account_id", account_id), ("symbol_id", symbol_id),
        ("from_timestamp_ms", from_timestamp_ms),
        ("to_timestamp_ms", to_timestamp_ms),
        ("max_pages_per_quote_window", max_pages_per_quote_window),
    ):
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError(f"{name} must be an integer.")
    if account_id <= 0 or symbol_id <= 0:
        raise ValueError("A positive DEMO account and symbol ID are required.")
    if from_timestamp_ms < 0 or to_timestamp_ms <= from_timestamp_ms:
        raise ValueError("A valid increasing UTC millisecond range is required.")
    if not 1 <= max_pages_per_quote_window <= 100:
        raise ValueError("Page limit must be between 1 and 100.")

    collected = {"BID": {}, "ASK": {}}
    window_start = from_timestamp_ms
    while window_start < to_timestamp_ms:
        window_end = min(to_timestamp_ms, window_start + MAX_TICK_WINDOW_MS)
        for quote_type in ("BID", "ASK"):
            cursor = window_end
            for _page_number in range(max_pages_per_quote_window):
                page = fetch_page(
                    account_id, symbol_id, quote_type, window_start, cursor
                )
                if not isinstance(page, dict) or not isinstance(page.get("ticks"), (list, tuple)):
                    raise ValueError("Tick page adapter returned an invalid page.")
                has_more = page.get("has_more")
                if not isinstance(has_more, bool):
                    raise ValueError("Tick page adapter must return boolean has_more.")
                for tick in page["ticks"]:
                    if not isinstance(tick, dict):
                        raise ValueError("Decoded tick rows must be objects.")
                    timestamp = tick.get("timestamp_ms")
                    price = tick.get("price")
                    if (isinstance(timestamp, bool) or not isinstance(timestamp, int)
                            or not window_start <= timestamp <= cursor
                            or isinstance(price, bool) or not isinstance(price, (int, float))
                            or price <= 0):
                        raise ValueError("Decoded tick is outside its requested window or invalid.")
                    collected[quote_type][timestamp] = {
                        "timestamp_ms": timestamp, "price": float(price),
                        "quote_type": quote_type,
                    }
                next_cursor = next_tick_page_to_timestamp(
                    cursor, page["ticks"], has_more=has_more
                )
                if next_cursor is None or next_cursor <= window_start:
                    break
                cursor = next_cursor
            else:
                raise ValueError("Tick history exceeded the configured page safety limit.")
        window_start = window_end

    return {
        quote_type: [rows[ts] for ts in sorted(rows)]
        for quote_type, rows in collected.items()
    }
