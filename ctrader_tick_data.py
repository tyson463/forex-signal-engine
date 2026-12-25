"""Pure helpers for reconstructing read-only cTrader historical bid/ask ticks.

cTrader tick history is requested separately for BID and ASK. The first
record carries an absolute millisecond timestamp; later records carry
millisecond deltas. Responses are newest-first. cTrader encodes later timestamps as signed
deltas from the previous tick (normally negative); deltas are accumulated.
A spread is only emitted when the opposite quote is recent enough.
"""
from __future__ import annotations

from bisect import bisect_right
from decimal import Decimal, InvalidOperation
from math import isfinite

MAX_TICK_WINDOW_MS = 7 * 24 * 60 * 60 * 1000
MAX_TO_TIMESTAMP_MS = 2_147_483_646_000
QUOTE_TYPES = {"BID": 1, "ASK": 2}
# Historical major-FX quotes wider than 100 pips are treated as corrupt
# observations, not market costs. This is a research-data guard, not an
# execution spread limit; execution continues to use fresh broker quotes.
MAX_HISTORICAL_SPREAD_PIPS = 100.0


def split_tick_windows(from_timestamp_ms: int, to_timestamp_ms: int,
                       window_size_ms: int = MAX_TICK_WINDOW_MS):
    """Split a valid historical range into contiguous, bounded inclusive windows."""
    values = (from_timestamp_ms, to_timestamp_ms, window_size_ms)
    if any(isinstance(value, bool) or not isinstance(value, int) for value in values):
        raise ValueError("Historical tick window bounds must be integers.")
    if (from_timestamp_ms < 0 or to_timestamp_ms <= from_timestamp_ms
            or window_size_ms <= 0 or window_size_ms > MAX_TICK_WINDOW_MS):
        raise ValueError("Historical tick window range or size is invalid.")
    windows = []
    start = from_timestamp_ms
    while start < to_timestamp_ms:
        end = min(to_timestamp_ms, start + window_size_ms)
        windows.append((start, end))
        start = end
    return windows


def build_tick_request(account_id: int, symbol_id: int, quote_type: str,
                       from_timestamp_ms: int, to_timestamp_ms: int):
    """Build a bounded historical BID or ASK request for a verified DEMO account."""
    if isinstance(account_id, bool) or not isinstance(account_id, int) or account_id <= 0:
        raise ValueError("A positive DEMO account ID is required.")
    if isinstance(symbol_id, bool) or not isinstance(symbol_id, int) or symbol_id <= 0:
        raise ValueError("A positive broker symbol ID is required.")
    quote_type = str(quote_type).upper()
    if quote_type not in QUOTE_TYPES:
        raise ValueError("Historical quote type must be BID or ASK.")
    for value in (from_timestamp_ms, to_timestamp_ms):
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError("Tick-history timestamps must be non-negative UTC milliseconds.")
    if from_timestamp_ms >= to_timestamp_ms:
        raise ValueError("Tick-history start must precede its end.")
    if to_timestamp_ms > MAX_TO_TIMESTAMP_MS:
        raise ValueError("Tick-history end exceeds the cTrader timestamp limit.")
    if to_timestamp_ms - from_timestamp_ms > MAX_TICK_WINDOW_MS:
        raise ValueError("cTrader historical tick windows cannot exceed seven days.")
    try:
        from ctrader_open_api.messages.OpenApiMessages_pb2 import ProtoOAGetTickDataReq
        from ctrader_open_api.messages.OpenApiModelMessages_pb2 import ProtoOAQuoteType
        request = ProtoOAGetTickDataReq()
        request.ctidTraderAccountId = account_id
        request.symbolId = symbol_id
        request.type = ProtoOAQuoteType.Value(quote_type)
        request.fromTimestamp = from_timestamp_ms
        request.toTimestamp = to_timestamp_ms
        return request
    except ImportError as exc:
        raise RuntimeError("Install the official cTrader Open API SDK.") from exc
    except (ValueError, TypeError, AttributeError) as exc:
        raise ValueError("The installed cTrader SDK does not support historical tick requests.") from exc


def decode_tick_series(tick_data, *, digits: int):
    """Accumulate newest-first signed timestamp deltas; each tick is an absolute price."""
    if isinstance(digits, bool) or not isinstance(digits, int) or not 0 <= digits <= 10:
        raise ValueError("Broker price precision must be between zero and ten digits.")
    quantum = Decimal(1).scaleb(-digits)
    rows = []
    timestamp_ms = None
    try:
        for item in tick_data:
            raw_timestamp = int(item.timestamp)
            raw_price = int(item.tick)
            if timestamp_ms is None:
                timestamp_ms = raw_timestamp
            else:
                timestamp_ms += raw_timestamp
            if timestamp_ms < 0 or raw_price <= 0:
                continue
            price = float((Decimal(raw_price) / Decimal(100000)).quantize(quantum))
            if price > 0:
                rows.append({"timestamp_ms": timestamp_ms, "price": price})
    except (AttributeError, TypeError, ValueError, OverflowError, InvalidOperation) as exc:
        raise ValueError("cTrader returned malformed historical tick data.") from exc
    # Responses are newest-first. Multiple ticks can share millisecond precision;
    # retain the first (newest) observation instead of silently replacing it
    # with an older price from the same millisecond.
    by_timestamp = {}
    for row in rows:
        by_timestamp.setdefault(row["timestamp_ms"], row["price"])
    return [{"timestamp_ms": ts, "price": by_timestamp[ts]} for ts in sorted(by_timestamp)]


def next_tick_page_to_timestamp(current_to_timestamp_ms: int, decoded_ticks,
                                *, has_more: bool):
    """Return cTrader's next inclusive TO cursor, or None when the series is complete.

    cTrader returns newest-first ticks and documents that the final tick's
    timestamp is reached by accumulating signed deltas. When hasMore is true,
    the next request must use that oldest returned timestamp as its TO value.
    The inclusive boundary intentionally overlaps one timestamp; callers
    deduplicate by (quote_type, timestamp_ms).
    """
    if not isinstance(has_more, bool):
        raise ValueError("has_more must be a boolean")
    if not has_more:
        return None
    if (isinstance(current_to_timestamp_ms, bool)
            or not isinstance(current_to_timestamp_ms, int)
            or current_to_timestamp_ms <= 0):
        raise ValueError("Current page cursor must be a positive UTC millisecond timestamp.")
    if not isinstance(decoded_ticks, (list, tuple)) or not decoded_ticks:
        raise ValueError("A truncated tick page must contain at least one decoded tick.")
    oldest = min(int(row["timestamp_ms"]) for row in decoded_ticks)
    if oldest <= 0 or oldest >= current_to_timestamp_ms:
        raise ValueError("Tick pagination made no backward progress.")
    return oldest


def pair_bid_ask_ticks(bid_ticks, ask_ticks, *, digits: int,
                       pip_size: float, max_quote_age_ms: int = 1000):
    """Pair each tick with the latest prior opposite-side quote within an age bound."""
    if isinstance(digits, bool) or not isinstance(digits, int) or not 0 <= digits <= 10:
        raise ValueError("Broker price precision must be between zero and ten digits.")
    if not isinstance(pip_size, (int, float)) or isinstance(pip_size, bool) or pip_size <= 0:
        raise ValueError("A positive instrument pip size is required.")
    if (isinstance(max_quote_age_ms, bool) or not isinstance(max_quote_age_ms, int)
            or max_quote_age_ms < 0 or max_quote_age_ms > 60000):
        raise ValueError("Quote alignment age must be between zero and 60000 milliseconds.")
    bids = sorted((int(x["timestamp_ms"]), float(x["price"])) for x in bid_ticks)
    asks = sorted((int(x["timestamp_ms"]), float(x["price"])) for x in ask_ticks)
    bid_times = [x[0] for x in bids]
    ask_times = [x[0] for x in asks]
    output = []
    for timestamp, bid in bids:
        idx = bisect_right(ask_times, timestamp) - 1
        if idx < 0 or timestamp - ask_times[idx] > max_quote_age_ms:
            continue
        ask = asks[idx][1]
        if ask < bid:
            continue
        spread_pips = (ask - bid) / float(pip_size)
        if not isfinite(spread_pips) or spread_pips <= 0 or spread_pips > MAX_HISTORICAL_SPREAD_PIPS:
            continue
        output.append({"timestamp_ms": timestamp, "bid": bid, "ask": ask,
                       "spread": ask - bid, "spread_pips": spread_pips,
                       "quote_age_ms": timestamp - ask_times[idx]})
    for timestamp, ask in asks:
        idx = bisect_right(bid_times, timestamp) - 1
        if idx < 0 or timestamp - bid_times[idx] > max_quote_age_ms:
            continue
        bid = bids[idx][1]
        if ask < bid:
            continue
        spread_pips = (ask - bid) / float(pip_size)
        if not isfinite(spread_pips) or spread_pips <= 0 or spread_pips > MAX_HISTORICAL_SPREAD_PIPS:
            continue
        output.append({"timestamp_ms": timestamp, "bid": bid, "ask": ask,
                       "spread": ask - bid, "spread_pips": spread_pips,
                       "quote_age_ms": timestamp - bid_times[idx]})
    unique = {row["timestamp_ms"]: row for row in output}
    return [unique[ts] for ts in sorted(unique)]


def summarize_bid_ask_tick_maps(bid_prices, ask_prices, *, pip_size: float, max_quote_age_ms: int = 1000):
    """Compute aligned spread percentiles from timestamp->price maps without materializing tick rows."""
    from datetime import datetime, timezone
    from math import ceil, isfinite

    if not isinstance(bid_prices, dict) or not isinstance(ask_prices, dict):
        raise ValueError("BID and ASK prices must be timestamp mappings")
    if (isinstance(pip_size, bool) or not isinstance(pip_size, (int, float))
            or not isfinite(float(pip_size)) or pip_size <= 0):
        raise ValueError("A positive instrument pip size is required")
    if (isinstance(max_quote_age_ms, bool) or not isinstance(max_quote_age_ms, int)
            or not 0 <= max_quote_age_ms <= 60000):
        raise ValueError("Quote alignment age must be between zero and 60000 milliseconds")

    bid_times = sorted(bid_prices)
    ask_times = sorted(ask_prices)
    if not bid_times or not ask_times:
        event_count = len(set(bid_times).union(ask_times))
        return {"overall": {"sample_count": 0, "p50": None, "p90": None, "p95": None, "max": None},
                "by_utc_hour": {}, "clock": "UTC", "method": "nearest_rank_empirical",
                "zero_spread_count": 0,
                "data_quality": {
                    "quote_event_count": event_count,
                    "aligned_quote_event_count": 0,
                    "stale_or_unmatched_event_count": event_count,
                    "crossed_quote_event_count": 0,
                    "implausible_spread_quote_count": 0,
                    "positive_spread_quote_count": 0,
                }}
    event_times = sorted(set(bid_times).union(ask_times))
    bid_index = ask_index = 0
    spreads = []
    hourly = {}
    zero_spread_count = 0
    aligned_quote_event_count = 0
    stale_or_unmatched_event_count = 0
    crossed_quote_event_count = 0
    implausible_spread_quote_count = 0

    for timestamp in event_times:
        while bid_index + 1 < len(bid_times) and bid_times[bid_index + 1] <= timestamp:
            bid_index += 1
        while ask_index + 1 < len(ask_times) and ask_times[ask_index + 1] <= timestamp:
            ask_index += 1
        if bid_index >= len(bid_times) or ask_index >= len(ask_times):
            stale_or_unmatched_event_count += 1
            continue
        bid_ts, ask_ts = bid_times[bid_index], ask_times[ask_index]
        if bid_ts > timestamp or ask_ts > timestamp:
            stale_or_unmatched_event_count += 1
            continue
        bid, ask = float(bid_prices[bid_ts]), float(ask_prices[ask_ts])
        bid_event, ask_event = timestamp in bid_prices, timestamp in ask_prices
        aligned = ((bid_event and timestamp - ask_ts <= max_quote_age_ms)
                   or (ask_event and timestamp - bid_ts <= max_quote_age_ms))
        if not aligned:
            stale_or_unmatched_event_count += 1
            continue
        aligned_quote_event_count += 1
        if ask < bid:
            crossed_quote_event_count += 1
            continue
        spread = (ask - bid) / float(pip_size)
        if not isfinite(spread) or spread < 0:
            continue
        # A zero-width quote is not a usable estimate of executable trading
        # cost. Exclude it from empirical percentiles rather than allowing
        # synthetic/equal BID-ASK updates to force the p90 cost to zero.
        if spread == 0:
            zero_spread_count += 1
            continue
        if spread > MAX_HISTORICAL_SPREAD_PIPS:
            implausible_spread_quote_count += 1
            continue
        spreads.append(spread)
        hour = datetime.fromtimestamp(timestamp / 1000, tz=timezone.utc).hour
        hourly.setdefault(hour, []).append(spread)

    def stats(samples):
        ordered = sorted(samples)
        count = len(ordered)
        if not count:
            return {"sample_count": 0, "p50": None, "p90": None, "p95": None, "max": None}
        def nearest_rank(percent):
            return ordered[max(0, ceil(percent * count) - 1)]
        return {
            "sample_count": count,
            "p50": round(nearest_rank(0.50), 6),
            "p90": round(nearest_rank(0.90), 6),
            "p95": round(nearest_rank(0.95), 6),
            "max": round(ordered[-1], 6),
        }

    return {
        "overall": stats(spreads),
        "by_utc_hour": {str(hour): stats(samples) for hour, samples in sorted(hourly.items())},
        "clock": "UTC",
        "method": "nearest_rank_empirical_positive_spreads",
        "zero_spread_count": zero_spread_count,
        "data_quality": {
            "quote_event_count": len(event_times),
            "aligned_quote_event_count": aligned_quote_event_count,
            "stale_or_unmatched_event_count": stale_or_unmatched_event_count,
            "crossed_quote_event_count": crossed_quote_event_count,
            "implausible_spread_quote_count": implausible_spread_quote_count,
            "positive_spread_quote_count": len(spreads),
        },
    }


def summarize_spread_distribution(paired_ticks):
    """Summarize observed spread costs overall and by UTC hour (no interpolation)."""
    from datetime import datetime, timezone
    from math import ceil, isfinite

    buckets = {}
    values = []
    zero_spread_count = 0
    implausible_spread_count = 0
    for row in paired_ticks:
        timestamp = row.get("timestamp_ms")
        spread = row.get("spread_pips")
        if (isinstance(timestamp, bool) or not isinstance(timestamp, int)
                or isinstance(spread, bool) or not isinstance(spread, (int, float))
                or not isfinite(float(spread)) or spread < 0):
            continue
        if float(spread) == 0:
            zero_spread_count += 1
            continue
        if float(spread) > MAX_HISTORICAL_SPREAD_PIPS:
            implausible_spread_count += 1
            continue
        hour = datetime.fromtimestamp(timestamp / 1000, tz=timezone.utc).hour
        values.append(float(spread))
        buckets.setdefault(hour, []).append(float(spread))

    def stats(samples):
        ordered = sorted(samples)
        count = len(ordered)
        if not count:
            return {"sample_count": 0, "p50": None, "p90": None, "p95": None, "max": None}
        def nearest_rank(percent):
            return ordered[max(0, ceil(percent * count) - 1)]
        return {
            "sample_count": count,
            "p50": round(nearest_rank(0.50), 6),
            "p90": round(nearest_rank(0.90), 6),
            "p95": round(nearest_rank(0.95), 6),
            "max": round(ordered[-1], 6),
        }

    return {
        "overall": stats(values),
        "by_utc_hour": {str(hour): stats(samples) for hour, samples in sorted(buckets.items())},
        "clock": "UTC",
        "method": "nearest_rank_empirical_positive_spreads",
        "zero_spread_count": zero_spread_count,
        "implausible_spread_count": implausible_spread_count,
    }
