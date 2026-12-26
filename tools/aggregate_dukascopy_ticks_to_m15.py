#!/usr/bin/env python3
"""Aggregate Dukascopy-node bid/ask tick CSV into the independent M15 importer format.

Input columns: timestamp,askPrice,bidPrice (optional askVolume,bidVolume).
Timestamps are Unix milliseconds in UTC. Each output candle uses bid OHLC and
the nearest-rank 90th percentile of observed tick spreads for that M15 bar.
"""
from __future__ import annotations

import argparse
import csv
import math
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

BAR_MS = 15 * 60 * 1000


def _p90(values: list[float]) -> float:
    ordered = sorted(values)
    return ordered[max(0, math.ceil(0.90 * len(ordered)) - 1)]


def aggregate_ticks(path: Path, symbol: str, output: Path) -> dict:
    symbol = symbol.upper()
    if len(symbol) != 6 or not symbol.isalpha():
        raise ValueError("symbol must be a six-letter FX pair")
    pip_size = 0.01 if symbol.endswith("JPY") else 0.0001
    bars = {}
    rejected = defaultdict(int)
    received = 0
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        required = {"timestamp", "askPrice", "bidPrice"}
        if not reader.fieldnames or not required.issubset(set(reader.fieldnames)):
            raise ValueError("tick CSV requires timestamp,askPrice,bidPrice")
        for row in reader:
            received += 1
            try:
                stamp_ms = int(row["timestamp"])
                ask = float(row["askPrice"])
                bid = float(row["bidPrice"])
                if stamp_ms <= 0 or not math.isfinite(ask) or not math.isfinite(bid):
                    raise ValueError("non_finite_or_invalid_tick")
                if bid <= 0 or ask < bid:
                    raise ValueError("invalid_bid_ask")
            except (ValueError, TypeError, OverflowError) as exc:
                reason = str(exc) if str(exc) else "invalid_tick"
                rejected[reason] += 1
                continue
            bucket = stamp_ms // BAR_MS * BAR_MS
            item = bars.get(bucket)
            if item is None:
                item = {"open": bid, "high": bid, "low": bid, "close": bid,
                        "spreads": [], "tick_count": 0}
                bars[bucket] = item
            item["high"] = max(item["high"], bid)
            item["low"] = min(item["low"], bid)
            item["close"] = bid
            item["spreads"].append((ask - bid) / pip_size)
            item["tick_count"] += 1

    if not bars:
        raise ValueError("no valid bid/ask ticks found")
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(("symbol", "timestamp", "open", "high", "low", "close",
                         "tick_volume", "spread_pips"))
        for bucket, item in sorted(bars.items()):
            timestamp = int(bucket // 1000)
            writer.writerow((
                symbol, timestamp, f'{item["open"]:.10f}', f'{item["high"]:.10f}',
                f'{item["low"]:.10f}', f'{item["close"]:.10f}',
                item["tick_count"], f'{_p90(item["spreads"]):.8f}',
            ))
    return {
        "symbol": symbol, "tick_rows_received": received,
        "valid_ticks": sum(item["tick_count"] for item in bars.values()),
        "rejected_ticks": sum(rejected.values()), "rejection_reasons": dict(rejected),
        "m15_bars": len(bars), "output": str(output),
        "first_bar_utc": datetime.fromtimestamp(min(bars) / 1000, tz=timezone.utc).isoformat(),
        "last_bar_utc": datetime.fromtimestamp(max(bars) / 1000, tz=timezone.utc).isoformat(),
        "spread_method": "per_bar_nearest_rank_p90_of_tick_ask_minus_bid",
        "price_side": "BID",
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tick_csv", type=Path)
    parser.add_argument("--symbol", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    import json
    print(json.dumps(aggregate_ticks(args.tick_csv, args.symbol, args.output), sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
