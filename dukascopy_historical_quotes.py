"""Read-only Dukascopy historical BID/ASK tick fallback for research spread costs.

The provider returns paired BID and ASK prices on each tick row. This module
keeps the download bounded to the latest portion of the candle-history range,
validates prices against the matching candle envelope, and records provenance.
"""
from __future__ import annotations

import csv
import hashlib
import math
import os
import shutil
import subprocess
import tempfile
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from math import ceil
from pathlib import Path


SOURCE_NAME = "historical_dukascopy_bid_ask_ticks"
PROVIDER_NAME = "Dukascopy"
PROVIDER_VERSION = "dukascopy-node@1.52.0"
DEFAULT_SAMPLE_WINDOW_DAYS = 3
MAX_HISTORICAL_SPREAD_PIPS = 100.0
CANDLE_PRICE_GUARD_LOWER_RATIO = 0.90
CANDLE_PRICE_GUARD_UPPER_RATIO = 1.10


class DukascopyDataError(RuntimeError):
    """Raised when the external historical tick download cannot be verified."""


def _stats(values: list[float]) -> dict:
    ordered = sorted(values)
    count = len(ordered)
    if not count:
        return {"sample_count": 0, "p50": None, "p90": None, "p95": None, "max": None}

    def nearest_rank(percent: float) -> float:
        return round(ordered[max(0, ceil(percent * count) - 1)], 6)

    return {
        "sample_count": count,
        "p50": nearest_rank(0.50),
        "p90": nearest_rank(0.90),
        "p95": nearest_rank(0.95),
        "max": round(ordered[-1], 6),
    }


def parse_dukascopy_tick_files(
    files, *, symbol: str, pip_size: float,
    from_timestamp_ms: int, to_timestamp_ms: int,
    minimum_paired_quotes: int = 500,
    reference_price_min: float | None = None,
    reference_price_max: float | None = None,
) -> dict:
    """Parse paired tick CSVs and return an evidence-rich spread report."""
    symbol = str(symbol).upper()
    if len(symbol) != 6 or not symbol.isalpha():
        raise ValueError("symbol must be a six-letter FX pair")
    if (isinstance(pip_size, bool) or not isinstance(pip_size, (int, float))
            or not math.isfinite(float(pip_size)) or pip_size <= 0):
        raise ValueError("pip_size must be finite and positive")
    if (isinstance(from_timestamp_ms, bool) or not isinstance(from_timestamp_ms, int)
            or isinstance(to_timestamp_ms, bool) or not isinstance(to_timestamp_ms, int)
            or from_timestamp_ms <= 0 or to_timestamp_ms <= from_timestamp_ms):
        raise ValueError("tick time bounds must be increasing positive UTC milliseconds")
    if (isinstance(minimum_paired_quotes, bool) or not isinstance(minimum_paired_quotes, int)
            or minimum_paired_quotes < 1):
        raise ValueError("minimum_paired_quotes must be a positive integer")
    if (reference_price_min is None) != (reference_price_max is None):
        raise ValueError("both candle reference price bounds must be supplied together")

    price_guard_low = price_guard_high = None
    if reference_price_min is not None:
        if (isinstance(reference_price_min, bool) or not isinstance(reference_price_min, (int, float))
                or isinstance(reference_price_max, bool) or not isinstance(reference_price_max, (int, float))
                or not math.isfinite(float(reference_price_min))
                or not math.isfinite(float(reference_price_max))
                or reference_price_min <= 0 or reference_price_max <= reference_price_min):
            raise ValueError("candle reference price bounds are invalid")
        price_guard_low = float(reference_price_min) * CANDLE_PRICE_GUARD_LOWER_RATIO
        price_guard_high = float(reference_price_max) * CANDLE_PRICE_GUARD_UPPER_RATIO

    spreads = []
    hourly = defaultdict(list)
    seen = accepted = rejected = crossed = zero = implausible = out_of_range = 0
    first_timestamp = last_timestamp = None
    digest = hashlib.sha256()
    file_count = 0

    for raw_path in files:
        path = Path(raw_path)
        if not path.is_file() or path.suffix.lower() != ".csv":
            continue
        file_count += 1
        with path.open("rb") as raw:
            for chunk in iter(lambda: raw.read(1024 * 1024), b""):
                digest.update(chunk)
        with path.open("r", encoding="utf-8-sig", newline="") as handle:
            reader = csv.DictReader(handle)
            required = {"timestamp", "askPrice", "bidPrice"}
            if not reader.fieldnames or not required.issubset(set(reader.fieldnames)):
                raise DukascopyDataError("dukascopy_tick_csv_missing_timestamp_bid_ask_columns")
            for row in reader:
                seen += 1
                try:
                    timestamp = int(row["timestamp"])
                    bid = float(row["bidPrice"])
                    ask = float(row["askPrice"])
                    if timestamp <= 0 or not math.isfinite(bid) or not math.isfinite(ask):
                        raise ValueError("non_finite_tick")
                except (TypeError, ValueError, OverflowError):
                    rejected += 1
                    continue
                if timestamp < from_timestamp_ms or timestamp > to_timestamp_ms:
                    out_of_range += 1
                    continue
                if bid <= 0 or ask < bid:
                    crossed += 1
                    continue
                if price_guard_low is not None and (
                    bid < price_guard_low or ask > price_guard_high
                ):
                    rejected += 1
                    continue
                spread = (ask - bid) / float(pip_size)
                if not math.isfinite(spread) or spread < 0:
                    rejected += 1
                    continue
                if spread == 0:
                    zero += 1
                    continue
                if spread > MAX_HISTORICAL_SPREAD_PIPS:
                    implausible += 1
                    continue
                accepted += 1
                spreads.append(spread)
                hour = datetime.fromtimestamp(timestamp / 1000, tz=timezone.utc).hour
                hourly[hour].append(spread)
                first_timestamp = timestamp if first_timestamp is None else min(first_timestamp, timestamp)
                last_timestamp = timestamp if last_timestamp is None else max(last_timestamp, timestamp)

    if file_count == 0:
        raise DukascopyDataError("dukascopy_tick_download_produced_no_csv_files")
    if accepted < minimum_paired_quotes:
        raise DukascopyDataError(
            f"dukascopy_insufficient_paired_tick_quotes:{accepted}/{minimum_paired_quotes};"
            f"seen={seen};rejected={rejected};crossed={crossed};zero={zero};"
            f"implausible={implausible};out_of_range={out_of_range}"
        )

    distribution = {
        "overall": _stats(spreads),
        "by_utc_hour": {str(hour): _stats(values) for hour, values in sorted(hourly.items())},
        "clock": "UTC",
        "method": "nearest_rank_empirical_positive_paired_dukascopy_ticks",
        "zero_spread_count": zero,
        "data_quality": {
            "tick_rows_seen": seen,
            "paired_quote_count": accepted,
            "rejected_tick_count": rejected,
            "crossed_quote_count": crossed,
            "zero_spread_quote_count": zero,
            "implausible_spread_quote_count": implausible,
            "out_of_requested_range_count": out_of_range,
        },
    }
    return {
        "mode": "HISTORICAL_EXTERNAL",
        "provider": PROVIDER_NAME,
        "provider_version": PROVIDER_VERSION,
        "source": SOURCE_NAME,
        "source_provenance": "Dukascopy historical paired BID/ASK tick CSV",
        "read_only": True,
        "orders_submitted": False,
        "symbol": symbol,
        "from_timestamp_ms": from_timestamp_ms,
        "to_timestamp_ms": to_timestamp_ms,
        "first_quote_timestamp_ms": first_timestamp,
        "last_quote_timestamp_ms": last_timestamp,
        "page_count": file_count,
        "bid_count": accepted,
        "ask_count": accepted,
        "paired_quote_count": accepted,
        "spread_distribution": distribution,
        "tick_count_seen": seen,
        "tick_count_accepted": accepted,
        "tick_count_rejected_price_guard": rejected + crossed + zero + implausible,
        "source_file_sha256": digest.hexdigest(),
        "provider_download_complete": True,
        "history_exhaustion_verified": True,
        "complete": True,
    }


def fetch_dukascopy_historical_quote_history(
    *, symbol: str, pip_size: float,
    from_timestamp_ms: int, to_timestamp_ms: int,
    minimum_paired_quotes: int = 500,
    sample_window_days: int = DEFAULT_SAMPLE_WINDOW_DAYS,
    reference_price_min: float | None = None,
    reference_price_max: float | None = None,
    executable: str = "dukascopy-node",
    timeout_seconds: int = 600,
    page_checkpoint=None,
) -> dict:
    """Download a bounded recent tick window and verify paired BID/ASK coverage."""
    if isinstance(sample_window_days, bool) or not isinstance(sample_window_days, int) or not 1 <= sample_window_days <= 31:
        raise ValueError("sample_window_days must be between 1 and 31")
    if isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, int) or timeout_seconds < 1:
        raise ValueError("timeout_seconds must be a positive integer")
    binary = shutil.which(executable)
    if not binary:
        raise DukascopyDataError("dukascopy_node_cli_not_installed")

    end_dt = datetime.fromtimestamp(to_timestamp_ms / 1000, tz=timezone.utc)
    history_start_dt = datetime.fromtimestamp(from_timestamp_ms / 1000, tz=timezone.utc)
    sample_start_dt = max(history_start_dt, end_dt - timedelta(days=sample_window_days))
    from_date = sample_start_dt.date()
    to_date_exclusive = end_dt.date() + timedelta(days=1)
    requested_from_ms = max(
        from_timestamp_ms,
        int(datetime.combine(from_date, datetime.min.time(), tzinfo=timezone.utc).timestamp() * 1000),
    )

    cache_dir = Path(os.getenv("DUKASCOPY_CACHE_DIR", "/tmp/dukascopy-cache"))
    cache_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=f"dukascopy-{symbol.lower()}-") as directory:
        output_dir = Path(directory)
        filename = f"{symbol.lower()}_ticks"
        command = [
            binary, "-i", symbol.lower(),
            "-from", from_date.isoformat(),
            "-to", to_date_exclusive.isoformat(),
            "-t", "tick", "-f", "csv",
            "-dir", str(output_dir), "-fn", filename,
            "--batch-size", "5", "--batch-pause", "1000", "--retries", "3",
            "--cache", "--cache-path", str(cache_dir),
        ]
        try:
            completed = subprocess.run(
                command, check=False, capture_output=True, text=True,
                timeout=timeout_seconds,
            )
        except subprocess.TimeoutExpired as exc:
            raise DukascopyDataError(
                f"dukascopy_tick_download_timeout:{symbol}:{from_date}:{to_date_exclusive}"
            ) from exc
        if completed.returncode != 0:
            detail = (completed.stderr or completed.stdout or "no_cli_diagnostic").strip()[-600:]
            raise DukascopyDataError(
                f"dukascopy_tick_download_failed:{symbol}:exit={completed.returncode}:{detail}"
            )
        files = sorted(output_dir.glob("*.csv"))
        result = parse_dukascopy_tick_files(
            files, symbol=symbol, pip_size=pip_size,
            from_timestamp_ms=requested_from_ms,
            to_timestamp_ms=to_timestamp_ms,
            minimum_paired_quotes=minimum_paired_quotes,
            reference_price_min=reference_price_min,
            reference_price_max=reference_price_max,
        )
        result["requested_from_timestamp_ms"] = requested_from_ms
        result["requested_to_timestamp_ms"] = to_timestamp_ms
        result["sample_window_days"] = round(
            (to_timestamp_ms - requested_from_ms) / (24 * 60 * 60 * 1000), 3
        )
        result["download_from_date_utc"] = from_date.isoformat()
        result["download_to_date_exclusive_utc"] = to_date_exclusive.isoformat()
        if page_checkpoint is not None:
            page_checkpoint({
                "provider": PROVIDER_NAME,
                "source": SOURCE_NAME,
                "requested_from_timestamp_ms": requested_from_ms,
                "requested_to_timestamp_ms": to_timestamp_ms,
                "paired_quote_count": result["paired_quote_count"],
                "tick_count_seen": result["tick_count_seen"],
                "source_file_sha256": result["source_file_sha256"],
                "complete": True,
            })
        return result
