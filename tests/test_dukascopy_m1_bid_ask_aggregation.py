from __future__ import annotations

import csv
from pathlib import Path

import pytest

from tools.aggregate_dukascopy_m1_bid_ask_to_m15 import aggregate, read_side

BASE = 1_699_999_200_000


def _side(path: Path, *, offset: float, minutes: int = 15) -> None:
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=["timestamp", "open", "high", "low", "close", "volume"])
        writer.writeheader()
        for minute in range(minutes):
            stamp = BASE + minute * 60_000
            price = 1.1000 + minute * 0.00001 + offset
            writer.writerow({
                "timestamp": stamp, "open": price, "high": price + 0.00002,
                "low": price - 0.00002, "close": price + 0.00001, "volume": 10,
            })


def test_paired_m1_aggregates_to_one_m15_with_p90_spread(tmp_path: Path) -> None:
    bid_path, ask_path = tmp_path / "bid.csv", tmp_path / "ask.csv"
    _side(bid_path, offset=0.0)
    _side(ask_path, offset=0.00012)
    rows = aggregate(read_side(bid_path), read_side(ask_path), 0.0001)
    assert len(rows) == 1
    assert rows[0]["open"] == pytest.approx(1.1000)
    assert rows[0]["spread_pips"] == pytest.approx(1.2)
    assert rows[0]["tick_volume"] == ""


def test_one_sided_minute_excludes_only_affected_m15_bucket(tmp_path: Path) -> None:
    bid_path, ask_path = tmp_path / "bid.csv", tmp_path / "ask.csv"
    _side(bid_path, offset=0.0, minutes=30)
    _side(ask_path, offset=0.00012, minutes=30)
    ask_text = ask_path.read_text()
    # Remove ASK at minute 14 of the first M15 bucket.
    ask_path.write_text(ask_text.replace(f"{BASE + 14 * 60_000},", "REMOVED,", 1))
    # Restore a valid CSV by dropping the malformed row.
    lines = [line for line in ask_path.read_text().splitlines() if not line.startswith("REMOVED,")]
    ask_path.write_text("\n".join(lines) + "\n")
    rows = aggregate(read_side(bid_path), read_side(ask_path), 0.0001)
    assert len(rows) == 1
    assert rows[0]["timestamp"].endswith("22:15:00+00:00")


def test_missing_minute_on_both_sides_excludes_partial_bucket(tmp_path: Path) -> None:
    bid_path, ask_path = tmp_path / "bid.csv", tmp_path / "ask.csv"
    _side(bid_path, offset=0.0)
    _side(ask_path, offset=0.00012)
    bid, ask = read_side(bid_path), read_side(ask_path)
    missing = next(iter(bid))
    bid.pop(missing)
    ask.pop(missing)
    assert aggregate(bid, ask, 0.0001) == []
