"""Build the existing research tournament input from independently stored M15 candles.

This adapter is read-only. It does not access cTrader, credentials, order routes,
or trading controls. Missing spread observations remain ineligible for costed
research rather than being replaced with a guessed/current spread.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timezone
import math
from typing import Iterable, Mapping, Any

from tools.research_market_calendar import count_missing_m15_bars

M15_SECONDS = 900


def _p90(values: list[float]) -> float:
    ordered = sorted(float(value) for value in values)
    if not ordered:
        raise ValueError("spread observations are empty")
    # Nearest-rank empirical 90th percentile; deterministic for small samples.
    return ordered[max(0, int(0.90 * len(ordered) + 0.999999) - 1)]


def build_independent_history(
    rows: Iterable[Mapping[str, Any]], *, min_spread_observations: int = 20,
    progress_callback=None, progress_interval: int = 1000,
) -> dict:
    """Return (history_result, pip_sizes, spreads_pips, hourly_spreads, quality).

    Each row must contain symbol, candle_at, OHLC and may contain spread_pips.
    Candles are split at every missing M15 interval; no gap is bridged.
    """
    if progress_interval < 1:
        raise ValueError("progress_interval must be positive")
    grouped = defaultdict(list)
    rows_processed = 0
    for raw in rows:
        # The loader already yields mappings; avoid copying every row twice.
        row = raw
        symbol = str(row["symbol"]).upper()
        if len(symbol) != 6 or not symbol.isalpha():
            raise ValueError(f"invalid FX symbol: {symbol}")
        stamp = row["candle_at"]
        if stamp.tzinfo is None or stamp.utcoffset() is None:
            raise ValueError("candle_at must be timezone-aware")
        stamp = stamp.astimezone(timezone.utc)
        if stamp.second or stamp.microsecond or stamp.minute % 15:
            raise ValueError("candle_at is not aligned to M15")
        candle = {"timestamp": int(stamp.timestamp()), "complete": True}
        for key in ("open", "high", "low", "close"):
            value = float(row[key])
            if not math.isfinite(value) or value <= 0:
                raise ValueError(f"invalid {key} price")
            candle[key] = value
        if candle["high"] < max(candle["open"], candle["close"], candle["low"]):
            raise ValueError("invalid candle high")
        if candle["low"] > min(candle["open"], candle["close"], candle["high"]):
            raise ValueError("invalid candle low")
        spread = row.get("spread_pips")
        candle["spread_pips"] = None if spread is None else float(spread)
        if candle["spread_pips"] is not None and (
            not math.isfinite(candle["spread_pips"]) or candle["spread_pips"] < 0
        ):
            raise ValueError("invalid spread_pips")
        grouped[symbol].append(candle)
        rows_processed += 1
        if progress_callback is not None and rows_processed % progress_interval == 0:
            progress_callback(rows_processed)

    if progress_callback is not None and rows_processed % progress_interval:
        progress_callback(rows_processed)

    history, pip_sizes, spreads, hourly, quality = {}, {}, {}, {}, {}
    for symbol, candles in sorted(grouped.items()):
        candles.sort(key=lambda item: item["timestamp"])
        if any(a["timestamp"] == b["timestamp"] for a, b in zip(candles, candles[1:])):
            raise ValueError(f"duplicate candle timestamp for {symbol}")
        segments, current = [], []
        gap_count = 0
        segment_break_count = 0
        for candle in candles:
            if current and candle["timestamp"] - current[-1]["timestamp"] != M15_SECONDS:
                missing = count_missing_m15_bars(current[-1]["timestamp"], candle["timestamp"])
                gap_count += missing
                segment_break_count += 1
                segments.append(current)
                current = []
            current.append(candle)
        if current:
            segments.append(current)

        observations = [c for c in candles if c["spread_pips"] is not None]
        if len(observations) < min_spread_observations:
            quality[symbol] = {
                "candle_count": len(candles), "segment_count": len(segments),
                "gap_count": gap_count, "segment_break_count": segment_break_count,
                "spread_observation_count": len(observations),
                "eligible_for_costed_research": False,
                "reason": "insufficient_independent_spread_observations",
            }
            continue

        overall = _p90([c["spread_pips"] for c in observations])
        hourly_values = defaultdict(list)
        for candle in observations:
            hour = datetime.fromtimestamp(
                candle["timestamp"], tz=timezone.utc
            ).hour
            hourly_values[hour].append(candle["spread_pips"])
        hourly[symbol] = {
            hour: _p90(values) if len(values) >= min_spread_observations else overall
            for hour, values in hourly_values.items()
        }
        pip_sizes[symbol] = 0.01 if symbol.endswith("JPY") else 0.0001
        spreads[symbol] = overall
        history[symbol] = {
            "timeframe": "M15", "candles": candles, "segments": segments,
            "candle_count": len(candles), "pages_fetched": 0,
            "segment_lengths": [len(segment) for segment in segments],
            "gap_count": gap_count, "segment_break_count": segment_break_count,
            "contiguous": segment_break_count == 0,
            "expected_bar_count": len(candles) + gap_count,
            "observed_bar_count": len(candles),
            "missing_bar_count": gap_count,
            "coverage_ratio": len(candles) / (len(candles) + gap_count) if candles else 0.0,
            "data_quality": {"source": "independent_research_market_candles"},
        }
        quality[symbol] = {
            "candle_count": len(candles), "segment_count": len(segments),
            "gap_count": gap_count, "segment_break_count": segment_break_count,
            "spread_observation_count": len(observations),
            "eligible_for_costed_research": True, "spread_p90_pips": overall,
        }

    if not history:
        raise ValueError("no symbols meet independent M15 and spread-data requirements")
    return {"history": history}, pip_sizes, spreads, hourly, quality


def load_independent_history(
    conn, *, min_spread_observations: int = 20,
    batch_size: int = 5000, progress_callback=None,
):
    """Stream imported M15 rows in stable order and build tournament inputs.

    A named PostgreSQL cursor avoids buffering the complete query result in
    psycopg before the history builder consumes it. The callback is invoked
    after each batch so the caller can persist an independent job heartbeat.
    """
    if batch_size < 1:
        raise ValueError("batch_size must be positive")
    names = ("symbol", "candle_at", "open", "high", "low", "close", "spread_pips")

    def iter_rows():
        with conn.cursor(name="independent_m15_history_stream") as cursor:
            cursor.itersize = batch_size
            cursor.execute("""
                SELECT symbol,candle_at,open,high,low,close,spread_pips
                FROM research_market_candles
                WHERE timeframe='M15'
                ORDER BY symbol,candle_at
            """)
            while True:
                batch = cursor.fetchmany(batch_size)
                if not batch:
                    break
                for row in batch:
                    yield dict(zip(names, row)) if not isinstance(row, dict) else row

    return build_independent_history(
        iter_rows(), min_spread_observations=min_spread_observations,
        progress_callback=progress_callback,
        progress_interval=min(1000, batch_size),
    )
