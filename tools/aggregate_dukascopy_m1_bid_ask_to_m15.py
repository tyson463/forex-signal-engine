#!/usr/bin/env python3
"""Aggregate paired Dukascopy M1 BID/ASK candles into cost-aware M15 CSV.

The output is compatible with tools/import_research_m15_csv.py. Spread is the
nearest-rank p90 of minute-close ASK-BID spreads within each M15 bar. This is
an observed candle-close spread proxy, not tick-level intrabar spread history.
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
    if set(bid) != set(ask):
        missing_ask = len(set(bid) - set(ask))
        missing_bid = len(set(ask) - set(bid))
        raise ValueError(f"BID/ASK timestamp mismatch: {missing_ask} missing ASK, {missing_bid} missing BID")
    buckets: dict[int, list[int]] = defaultdict(list)
    for stamp in bid:
        buckets[(stamp // M15_MS) * M15_MS].append(stamp)
    output = []
    for start, stamps in sorted(buckets.items()):
        stamps.sort()
        # Do not emit partial M15 bars or bridge missing minute bars.
        if len(stamps) != 15 or stamps != list(range(start, start + M15_MS, M1_MS)):
            continue
        bid_rows = [bid[t] for t in stamps]
        spreads = [(ask[t]["close"] - bid[t]["close"]) / pip_size for t in stamps]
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
    rows = aggregate(bid, ask, pip_size)
    if not rows:
        raise SystemExit("No complete M15 bars with all 15 paired M1 observations")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=[
            "symbol", "timestamp", "open", "high", "low", "close",
            "tick_volume", "spread_pips",
        ])
        writer.writeheader()
        for row in rows:
            writer.writerow({"symbol": symbol, **row})
    print(f"symbol={symbol} bid_m1={len(bid)} ask_m1={len(ask)} "
          f"complete_m15={len(rows)} omitted_partial_m15={len(set(bid) // 15) if False else 0} "
          f"output={args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
