#!/usr/bin/env python3
"""Aggregate Dukascopy M1 BID/ASK candles into cost-aware M15 CSV.

Spread is nearest-rank p90 of paired minute-close ASK-BID spreads. This is a
candle-close proxy, not tick-level intrabar spread history. Any M15 bucket
without all 15 paired minutes is excluded; unmatched timestamps are reported.
"""
from __future__ import annotations

import argparse
import csv
import math
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

M1_MS = 60_000
M15_MS = 15 * M1_MS


def read_side(path: Path) -> dict[int, dict]:
    result = {}
    with path.open("r", newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        required = {"timestamp", "open", "high", "low", "close"}
        if not reader.fieldnames or not required.issubset(reader.fieldnames):
            raise ValueError(f"{path}: expected columns {sorted(required)}")
        for line, row in enumerate(reader, start=2):
            try:
                stamp = int(row["timestamp"])
                values = {key: float(row[key]) for key in ("open", "high", "low", "close")}
            except (TypeError, ValueError) as exc:
                raise ValueError(f"{path}:{line}: invalid timestamp or OHLC") from exc
            if stamp % M1_MS:
                raise ValueError(f"{path}:{line}: timestamp is not minute-aligned")
            if not all(math.isfinite(v) and v > 0 for v in values.values()):
                raise ValueError(f"{path}:{line}: prices must be finite and positive")
            if values["high"] < max(values["open"], values["close"], values["low"]):
                raise ValueError(f"{path}:{line}: invalid high")
            if values["low"] > min(values["open"], values["close"], values["high"]):
                raise ValueError(f"{path}:{line}: invalid low")
            if stamp in result:
                raise ValueError(f"{path}:{line}: duplicate timestamp {stamp}")
            result[stamp] = values
    if not result:
        raise ValueError(f"{path}: no M1 candles")
    return result


def nearest_rank_p90(values: list[float]) -> float:
    ordered = sorted(values)
    return ordered[max(0, math.ceil(0.90 * len(ordered)) - 1)]


def aggregate(bid: dict[int, dict], ask: dict[int, dict], pip_size: float) -> list[dict]:
    # Build buckets from the union so a one-sided timestamp cannot disappear
    # from the completeness audit. Only paired timestamps may contribute.
    buckets: dict[int, set[int]] = defaultdict(set)
    for stamp in set(bid) | set(ask):
        buckets[(stamp // M15_MS) * M15_MS].add(stamp)

    output = []
    for start, observed_stamps in sorted(buckets.items()):
        expected = list(range(start, start + M15_MS, M1_MS))
        # A valid bar requires all 15 minutes on BOTH sides. Never fill,
        # interpolate, or bridge a missing quote.
        if sorted(observed_stamps) != expected or any(t not in bid or t not in ask for t in expected):
            continue
        bid_rows = [bid[t] for t in expected]
        spreads = [(ask[t]["close"] - bid[t]["close"]) / pip_size for t in expected]
        if any(value < 0 or not math.isfinite(value) for value in spreads):
            raise ValueError(f"Invalid ASK-BID spread in M15 bucket {start}")
        output.append({
            "timestamp": datetime.fromtimestamp(start / 1000, tz=timezone.utc).isoformat(),
            "open": bid_rows[0]["open"],
            "high": max(row["high"] for row in bid_rows),
            "low": min(row["low"] for row in bid_rows),
            "close": bid_rows[-1]["close"],
            "tick_volume": "",
            "spread_pips": nearest_rank_p90(spreads),
        })
    return output


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bid", required=True, type=Path, help="Dukascopy M1 BID CSV")
    parser.add_argument("--ask", required=True, type=Path, help="Dukascopy M1 ASK CSV")
    parser.add_argument("--symbol", required=True, help="Six-letter FX symbol, e.g. EURUSD")
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    symbol = args.symbol.upper()
    if len(symbol) != 6 or not symbol.isalpha():
        parser.error("--symbol must be a six-letter FX pair")
    pip_size = 0.01 if symbol.endswith("JPY") else 0.0001
    bid, ask = read_side(args.bid), read_side(args.ask)
    bid_only, ask_only = set(bid) - set(ask), set(ask) - set(bid)
    bucket_starts = {(t // M15_MS) * M15_MS for t in set(bid) | set(ask)}
    rows = aggregate(bid, ask, pip_size)
    skipped_buckets = len(bucket_starts) - len(rows)
    if not rows:
        raise SystemExit(
            "No complete M15 bars with all 15 paired M1 observations; "
            f"bid_only={len(bid_only)} ask_only={len(ask_only)}"
        )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=[
            "symbol", "timestamp", "open", "high", "low", "close",
            "tick_volume", "spread_pips",
        ])
        writer.writeheader()
        for row in rows:
            writer.writerow({"symbol": symbol, **row})
    print(
        f"symbol={symbol} bid_m1={len(bid)} ask_m1={len(ask)} "
        f"bid_only={len(bid_only)} ask_only={len(ask_only)} "
        f"complete_m15={len(rows)} skipped_incomplete_m15={skipped_buckets} "
        f"output={args.output}"
    )
    if bid_only or ask_only:
        print("WARNING: unmatched M1 timestamps were not paired; affected M15 buckets were excluded.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
