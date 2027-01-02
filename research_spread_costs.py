"""Research-only conversion of observed historical BID/ASK ticks into cost inputs."""
from __future__ import annotations

from math import isfinite

from ctrader_historical_data import fetch_demo_historical_quote_history_resumable


MIN_PAIRED_QUOTES_FOR_COST_ESTIMATE = 500
# cTrader permits up to seven days per request, but daily subwindows reset the
# broker's per-window pagination cap. The total budget remains bounded per pair.
MAX_PAGES_PER_QUOTE_WINDOW = 256
MAX_TOTAL_QUOTE_PAGES = 4096
QUOTE_WINDOW_MS = 24 * 60 * 60 * 1000


def _normalise_quote_count(value):
    """Accept exact integer counts from JSON/protobuf adapters without truncation."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value >= 0 else None
    if isinstance(value, float):
        return int(value) if isfinite(value) and value >= 0 and value.is_integer() else None
    if isinstance(value, str):
        text = value.strip()
        if text.isdigit():
            return int(text)
    return None


def collect_empirical_spread_costs(
    history_result, *, client_id, client_secret, access_token, account_id,
    pip_sizes, authorized_accounts=None, fetch_history=None,
    minimum_paired_quotes=MIN_PAIRED_QUOTES_FOR_COST_ESTIMATE,
    symbol_checkpoint=None, symbol_result_checkpoint=None, page_checkpoint=None, resume_state=None,
):
    """Use per-symbol historical spread p90; never fall back to a live snapshot.

    The quote sample covers the entire available candle-history timestamp range.
    Each symbol is eligible only with enough aligned, non-crossed historical
    BID/ASK observations. Tick pagination continues to an empty page in each
    bounded subwindow; page safety limits fail closed rather than accepting a
    partial history as complete.
    """
    if not isinstance(history_result, dict) or not isinstance(history_result.get("history"), dict):
        raise ValueError("history_result must contain a history mapping")
    if not isinstance(pip_sizes, dict):
        raise ValueError("pip_sizes must be a mapping")
    if (isinstance(minimum_paired_quotes, bool)
            or not isinstance(minimum_paired_quotes, int)
            or minimum_paired_quotes < 1):
        raise ValueError("minimum_paired_quotes must be a positive integer")

    fetcher = fetch_history or fetch_demo_historical_quote_history_resumable
    costs, costs_by_hour, reports, errors = {}, {}, {}, {}
    if resume_state is not None:
        if not isinstance(resume_state, dict):
            raise ValueError("spread resume_state must be a mapping")
        for symbol, saved in resume_state.items():
            if (not isinstance(saved, dict) or saved.get("complete") is not True
                    or not isinstance(saved.get("report"), dict)
                    or saved["report"].get("history_exhaustion_verified") is not True):
                continue
            cost = saved.get("cost")
            hourly = saved.get("hourly", {})
            report = saved.get("report")
            if (not isinstance(cost, (int, float)) or isinstance(cost, bool)
                    or not isfinite(float(cost)) or cost <= 0
                    or not isinstance(hourly, dict) or not isinstance(report, dict)):
                raise ValueError(f"invalid durable spread checkpoint for {symbol}")
            costs[str(symbol)] = float(cost)
            costs_by_hour[str(symbol)] = hourly
            reports[str(symbol)] = report
    for symbol, item in sorted(history_result["history"].items()):
        if symbol in costs:
            continue
        if not isinstance(item, dict):
            errors[symbol] = "invalid_candle_history_record"
            continue
        if symbol_checkpoint is not None:
            symbol_checkpoint(symbol)
        candles = item.get("candles")
        symbol_id, digits = item.get("symbol_id"), item.get("digits")
        pip_size = pip_sizes.get(symbol)
        if (not isinstance(candles, list) or not candles
                or isinstance(symbol_id, bool) or not isinstance(symbol_id, int) or symbol_id <= 0
                or isinstance(digits, bool) or not isinstance(digits, int) or not 0 <= digits <= 10
                or isinstance(pip_size, bool) or not isinstance(pip_size, (int, float))
                or not isfinite(float(pip_size)) or pip_size <= 0):
            errors[symbol] = "missing_verified_symbol_metadata_or_candles"
            continue
        timestamps = []
        reference_lows, reference_highs = [], []
        for candle in candles:
            if not isinstance(candle, dict):
                continue
            timestamp = candle.get("timestamp")
            if isinstance(timestamp, int) and not isinstance(timestamp, bool) and timestamp > 0:
                timestamps.append(timestamp * 1000)
            low, high = candle.get("low"), candle.get("high")
            if (isinstance(low, (int, float)) and not isinstance(low, bool)
                    and isinstance(high, (int, float)) and not isinstance(high, bool)
                    and isfinite(float(low)) and isfinite(float(high))
                    and 0 < float(low) <= float(high)):
                reference_lows.append(float(low))
                reference_highs.append(float(high))
        if not timestamps:
            errors[symbol] = "no_valid_candle_timestamps"
            continue
        if not reference_lows or not reference_highs:
            errors[symbol] = "missing_valid_candle_price_bounds_for_quote_validation"
            continue
        reference_price_min = min(reference_lows)
        reference_price_max = max(reference_highs)
        if reference_price_max <= reference_price_min:
            errors[symbol] = "invalid_candle_price_range_for_quote_validation"
            continue
        end_ms = max(timestamps)
        start_ms = min(timestamps)
        if end_ms <= start_ms:
            errors[symbol] = "insufficient_candle_time_span"
            continue
        saved_quote_state = None
        saved_symbol_state = resume_state.get(symbol) if isinstance(resume_state, dict) else None
        if isinstance(saved_symbol_state, dict) and saved_symbol_state.get('complete') is not True:
            candidate_state = saved_symbol_state.get('quote_state')
            # Earlier collectors stopped on hasMore=false and used a shorter
            # history range. Their saved cursor cannot prove complete coverage,
            # so restart only this symbol's quote fetch while keeping candles.
            if (isinstance(candidate_state, dict)
                    and candidate_state.get("pagination_mode") == "backward_until_empty_page_v1"):
                saved_quote_state = candidate_state
        def persist_quote_page(checkpoint):
            if page_checkpoint is not None:
                page_checkpoint(symbol, checkpoint)
        try:
            result = fetcher(
                client_id=client_id, client_secret=client_secret,
                access_token=access_token, account_id=account_id,
                symbol_id=symbol_id, digits=digits, pip_size=float(pip_size),
                from_timestamp_ms=start_ms, to_timestamp_ms=end_ms,
                reference_price_min=reference_price_min,
                reference_price_max=reference_price_max,
                authorized_accounts=authorized_accounts,
                max_pages_per_quote_window=MAX_PAGES_PER_QUOTE_WINDOW,
                max_total_pages=MAX_TOTAL_QUOTE_PAGES,
                window_size_ms=QUOTE_WINDOW_MS,
                page_checkpoint=persist_quote_page if page_checkpoint is not None else None,
                resume_state=saved_quote_state,
            )
        except Exception as exc:
            # A transport/auth handshake timeout is account-wide, not a pair-level
            # data-quality result. Yield the same durable job immediately instead
            # of burning eleven sequential broker timeouts.
            message = str(exc)
            lowered = message.lower()
            transient_transport_markers = (
                "CANT_ROUTE_REQUEST", "timed out", "timeout",
                "transport failed", "connection was closed", "connectiondone",
            )
            if any(marker.lower() in lowered for marker in transient_transport_markers):
                raise
            errors[symbol] = f"{type(exc).__name__}:{message[:180]}"
            continue
        if (not isinstance(result, dict) or result.get("mode") != "DEMO"
                or result.get("account_id") != account_id
                or result.get("read_only") is not True
                or result.get("orders_submitted") is not False
                or result.get("complete") is not True):
            errors[symbol] = "historical_quote_response_not_verified_complete_demo_read_only"
            continue
        distribution = result.get("spread_distribution")
        overall = distribution.get("overall", {}) if isinstance(distribution, dict) else {}
        raw_sample_count = overall.get("sample_count")
        sample_count = _normalise_quote_count(raw_sample_count)
        p90 = overall.get("p90")
        if (isinstance(sample_count, bool) or not isinstance(sample_count, int)
                or sample_count < minimum_paired_quotes):
            errors[symbol] = (
                f"insufficient_paired_historical_quotes_for_cost_estimate:"
                f"{raw_sample_count}/{minimum_paired_quotes};"
                f"sample_count_type={type(raw_sample_count).__name__};"
                f"zero_spread_quotes={distribution.get('zero_spread_count', 0)};"
                f"bids={result.get('bid_count')};asks={result.get('ask_count')};"
                f"pages={result.get('page_count')}"
            )
            continue
        if (isinstance(p90, bool) or not isinstance(p90, (int, float))
                or not isfinite(float(p90))):
            errors[symbol] = f"invalid_empirical_spread_cost_p90:{p90}"
            continue
        if p90 <= 0:
            errors[symbol] = (
                f"nonpositive_empirical_spread_cost_p90:{p90};"
                f"samples={sample_count};bids={result.get('bid_count')};"
                f"asks={result.get('ask_count')};pages={result.get('page_count')}"
            )
            continue
        costs[symbol] = float(p90)
        hourly = {}
        by_hour = distribution.get("by_utc_hour", {})
        if isinstance(by_hour, dict):
            for raw_hour, hour_stats in by_hour.items():
                if not isinstance(hour_stats, dict):
                    continue
                hour_count = _normalise_quote_count(hour_stats.get("sample_count"))
                hour_p90 = hour_stats.get("p90")
                try:
                    hour = int(raw_hour)
                except (TypeError, ValueError):
                    continue
                if (0 <= hour <= 23 and isinstance(hour_count, int)
                        and not isinstance(hour_count, bool) and hour_count >= 20
                        and isinstance(hour_p90, (int, float))
                        and not isinstance(hour_p90, bool)
                        and isfinite(float(hour_p90)) and hour_p90 > 0):
                    hourly[hour] = float(hour_p90)
        costs_by_hour[symbol] = hourly
        reports[symbol] = {
            "spread_cost_pips_by_utc_hour_p90": {str(hour): value for hour, value in sorted(hourly.items())},
            "spread_cost_pips_p50": overall.get("p50"),
            "spread_cost_pips_p90": float(p90),
            "spread_cost_pips_p95": overall.get("p95"),
            "paired_quote_count": sample_count,
            "price_out_of_range_tick_count": result.get("price_out_of_range_tick_count", 0),
            "tick_count_seen": result.get("tick_count_seen"),
            "tick_count_accepted": result.get("tick_count_accepted"),
            "tick_count_rejected_price_guard": result.get("tick_count_rejected_price_guard"),
            "price_guard_rejected_min": result.get("price_guard_rejected_min"),
            "price_guard_rejected_max": result.get("price_guard_rejected_max"),
            "price_guard_rejected_samples": result.get("price_guard_rejected_samples", []),
            "price_guard_rejected_raw_samples": result.get("price_guard_rejected_raw_samples", []),
            "zero_spread_quote_count": distribution.get("zero_spread_count", 0),
            "quote_data_quality": distribution.get("data_quality", {}),
            "bid_count": result.get("bid_count"),
            "ask_count": result.get("ask_count"),
            "page_count": result.get("page_count"),
            "by_utc_hour": distribution.get("by_utc_hour", {}),
            "sample_window_days": round((end_ms - start_ms) / (24 * 60 * 60 * 1000), 3),
            "history_exhaustion_verified": True,
            "pagination_method": "backward_until_empty_page",
            "requested_from_timestamp_ms": start_ms,
            "requested_to_timestamp_ms": end_ms,
            "quote_window_hours": QUOTE_WINDOW_MS // (60 * 60 * 1000),
            "source": "historical_demo_bid_ask_ticks",
            "cost_method": "per_symbol_empirical_p90_spread_proxy",
        }
        if symbol_result_checkpoint is not None:
            symbol_result_checkpoint(symbol, {
                "complete": True, "cost": costs[symbol],
                "hourly": costs_by_hour[symbol], "report": reports[symbol],
            })
    return {
        "spreads_pips": costs,
        "spreads_pips_by_utc_hour": costs_by_hour,
        "reports": reports,
        "errors": errors,
        "minimum_paired_quotes": minimum_paired_quotes,
        "sample_window_days": "full_available_candle_history",
        "page_limits": {
            "per_quote_window": MAX_PAGES_PER_QUOTE_WINDOW,
            "total": MAX_TOTAL_QUOTE_PAGES,
            "quote_window_hours": QUOTE_WINDOW_MS // (60 * 60 * 1000),
        },
        "source": "historical_demo_bid_ask_ticks",
        "research_only": True,
        "orders_submitted": False,
    }
