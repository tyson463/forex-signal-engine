"""Research-only conversion of verified historical BID/ASK ticks into spread costs."""
from __future__ import annotations

from math import isfinite

from ctrader_historical_data import fetch_demo_historical_quote_history_resumable
from dukascopy_historical_quotes import (
    DukascopyDataError, fetch_dukascopy_historical_quote_history,
)

MIN_PAIRED_QUOTES_FOR_COST_ESTIMATE = 500
MAX_PAGES_PER_QUOTE_WINDOW = 256
MAX_TOTAL_QUOTE_PAGES = 4096
QUOTE_WINDOW_MS = 24 * 60 * 60 * 1000
DUKASCOPY_SAMPLE_WINDOW_DAYS = 1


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
    fetch_dukascopy_history=None,
    minimum_paired_quotes=MIN_PAIRED_QUOTES_FOR_COST_ESTIMATE,
    symbol_checkpoint=None, symbol_result_checkpoint=None, page_checkpoint=None, resume_state=None,
    sample_window_days=DUKASCOPY_SAMPLE_WINDOW_DAYS,
):
    """Use paired historical ticks, preferring Dukascopy over the sparse DEMO tick feed.

    Production collection uses Dukascopy's paired BID/ASK tick rows over the
    latest bounded portion of each symbol's candle-history range. The old
    cTrader DEMO collector remains injectable for controlled diagnostics/tests.
    Completed symbol checkpoints are reused without downloading them again.
    """
    if not isinstance(history_result, dict) or not isinstance(history_result.get("history"), dict):
        raise ValueError("history_result must contain a history mapping")
    if not isinstance(pip_sizes, dict):
        raise ValueError("pip_sizes must be a mapping")
    if (isinstance(minimum_paired_quotes, bool)
            or not isinstance(minimum_paired_quotes, int)
            or minimum_paired_quotes < 1):
        raise ValueError("minimum_paired_quotes must be a positive integer")
    if (isinstance(sample_window_days, bool) or not isinstance(sample_window_days, int)
            or not 1 <= sample_window_days <= 31):
        raise ValueError("sample_window_days must be between 1 and 31")

    use_injected_ctrader = fetch_history is not None
    ctrader_fetcher = fetch_history or fetch_demo_historical_quote_history_resumable
    dukascopy_fetcher = fetch_dukascopy_history or fetch_dukascopy_historical_quote_history
    costs, costs_by_hour, reports, errors, sources = {}, {}, {}, {}, set()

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
            sources.add(str(report.get("source") or "historical_demo_bid_ask_ticks"))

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

        def persist_quote_page(checkpoint):
            if page_checkpoint is not None:
                page_checkpoint(symbol, checkpoint)

        try:
            if use_injected_ctrader:
                result = ctrader_fetcher(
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
                    resume_state=None,
                )
            else:
                # The cTrader DEMO historical tick feed has returned large
                # volumes of 0.001/0.002 placeholder prices for this account.
                # Use an independent paired tick provider instead of weakening
                # the quote-alignment or price guards to force the 500 gate.
                result = None
                last_insufficient_error = None
                window_schedule = [
                    value for value in sorted({sample_window_days, 3, 5, 10})
                    if value >= sample_window_days
                ]
                for window_days in window_schedule:
                    try:
                        result = dukascopy_fetcher(
                            symbol=symbol, pip_size=float(pip_size),
                            from_timestamp_ms=start_ms, to_timestamp_ms=end_ms,
                            minimum_paired_quotes=minimum_paired_quotes,
                            sample_window_days=window_days,
                            reference_price_min=reference_price_min,
                            reference_price_max=reference_price_max,
                            page_checkpoint=persist_quote_page if page_checkpoint is not None else None,
                        )
                        break
                    except DukascopyDataError as exc:
                        if "dukascopy_insufficient_paired_tick_quotes" not in str(exc):
                            raise
                        last_insufficient_error = exc
                if result is None:
                    raise last_insufficient_error or DukascopyDataError(
                        "dukascopy_insufficient_paired_tick_quotes_after_10_days"
                    )
        except Exception as exc:
            message = str(exc)
            lowered = message.lower()
            transient_markers = (
                "CANT_ROUTE_REQUEST", "timed out", "timeout",
                "transport failed", "connection was closed", "connectiondone",
                "econnreset", "etimedout",
                "enotfound", "network", "socket", "http 429", "http 502", "http 503",
            )
            if any(marker.lower() in lowered for marker in transient_markers):
                raise
            errors[symbol] = f"{type(exc).__name__}:{message[:240]}"
            continue

        source = str(result.get("source") or (
            "historical_demo_bid_ask_ticks" if result.get("mode") == "DEMO" else ""
        )) if isinstance(result, dict) else ""
        verified_demo = (
            isinstance(result, dict) and result.get("mode") == "DEMO"
            and result.get("account_id") == account_id
            and source == "historical_demo_bid_ask_ticks"
        )
        verified_external = (
            isinstance(result, dict) and result.get("mode") == "HISTORICAL_EXTERNAL"
            and source == "historical_dukascopy_bid_ask_ticks"
            and result.get("provider") == "Dukascopy"
            and result.get("provider_download_complete") is True
        )
        if (not isinstance(result, dict) or not (verified_demo or verified_external)
                or result.get("read_only") is not True
                or result.get("orders_submitted") is not False
                or result.get("complete") is not True):
            errors[symbol] = "historical_quote_response_not_verified_complete_read_only"
            continue

        distribution = result.get("spread_distribution")
        overall = distribution.get("overall", {}) if isinstance(distribution, dict) else {}
        raw_sample_count = overall.get("sample_count")
        sample_count = _normalise_quote_count(raw_sample_count)
        p90 = overall.get("p90")
        if (sample_count is None or sample_count < minimum_paired_quotes):
            errors[symbol] = (
                f"insufficient_paired_historical_quotes_for_cost_estimate:"
                f"{raw_sample_count}/{minimum_paired_quotes};"
                f"sample_count_type={type(raw_sample_count).__name__};"
                f"zero_spread_quotes={distribution.get('zero_spread_count', 0)};"
                f"bids={result.get('bid_count')};asks={result.get('ask_count')};"
                f"pages={result.get('page_count')};source={source}"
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
        sources.add(source)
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
        history_exhaustion_verified = (
            result.get("history_exhaustion_verified") is True
            if result.get("history_exhaustion_verified") is not None
            else verified_demo
        )
        if not history_exhaustion_verified:
            errors[symbol] = "historical_quote_history_exhaustion_not_verified"
            costs.pop(symbol, None)
            costs_by_hour.pop(symbol, None)
            continue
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
            "sample_window_days": result.get("sample_window_days", round((end_ms - start_ms) / (24 * 60 * 60 * 1000), 3)),
            "history_exhaustion_verified": history_exhaustion_verified,
            "provider_download_complete": result.get("provider_download_complete", False),
            "provider": result.get("provider", "cTrader DEMO"),
            "provider_version": result.get("provider_version"),
            "source_provenance": result.get("source_provenance"),
            "source_file_sha256": result.get("source_file_sha256"),
            "pagination_method": result.get("pagination_method", "backward_until_empty_page" if verified_demo else "provider_completed_download"),
            "requested_from_timestamp_ms": result.get("requested_from_timestamp_ms", start_ms),
            "requested_to_timestamp_ms": result.get("requested_to_timestamp_ms", end_ms),
            "quote_window_hours": QUOTE_WINDOW_MS // (60 * 60 * 1000) if verified_demo else None,
            "source": source,
            "cost_method": "per_symbol_empirical_p90_spread_proxy",
        }
        if symbol_result_checkpoint is not None:
            symbol_result_checkpoint(symbol, {
                "complete": True, "cost": costs[symbol],
                "hourly": costs_by_hour[symbol], "report": reports[symbol],
            })

    unique_sources = sorted(sources)
    source_label = (
        unique_sources[0] if len(unique_sources) == 1
        else "mixed_historical_bid_ask_tick_sources" if unique_sources
        else "no_verified_historical_bid_ask_source"
    )
    return {
        "spreads_pips": costs,
        "spreads_pips_by_utc_hour": costs_by_hour,
        "reports": reports,
        "errors": errors,
        "minimum_paired_quotes": minimum_paired_quotes,
        "sample_window_days": sample_window_days if not use_injected_ctrader else "injected_cTrader_history",
        "page_limits": {
            "per_quote_window": MAX_PAGES_PER_QUOTE_WINDOW,
            "total": MAX_TOTAL_QUOTE_PAGES,
            "quote_window_hours": QUOTE_WINDOW_MS // (60 * 60 * 1000),
        },
        "source": source_label,
        "research_only": True,
        "orders_submitted": False,
    }
