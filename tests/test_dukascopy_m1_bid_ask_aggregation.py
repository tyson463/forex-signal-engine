from __future__ import annotations

import csv
from pathlib import Path

import pytest

from tools.aggregate_dukascopy_m1_bid_ask_to_m15 import aggregate, read_side


def _side(path: Path, *, offset: float) -> None:
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=["timestamp", "open", "high", "low", "close", "volume"])
        writer.writeheader()
        for minute in range(15):
            stamp = 1_699_999_200_000 + minute * 60_000
            price = 1.1000 + minute * 0.00001 + offset
            writer.writerow({
                "timestamp": stamp, "open": price, "high": price + 0.00002,
                "low": price - 0.00002, "close": price + 0.00001, "volume": 10,
            })


def test_paired_m1_aggregates_to_one_m15_with_p90_spread(tmp_path: Path) -> None:
    bid_path, ask_path = tmp_path / "bid.csv", tmp_path / "ask.csv"
    _side(bid_path, offset=0.0)
    _side(ask_path, offset=0.00012)
    bid, ask = read_side(bid_path), read_side(ask_path)
    rows = aggregate(bid, ask, 0.0001)
    assert len(rows) == 1
    assert rows[0]["open"] == pytest.approx(1.1000)
    assert rows[0]["spread_pips"] == pytest.approx(1.2)
    assert rows[0]["tick_volume"] == ""


def test_mismatched_bid_ask_timestamps_rejected(tmp_path: Path) -> None:
    bid_path, ask_path = tmp_path / "bid.csv", tmp_path / "ask.csv"
    _side(bid_path, offset=0.0)
    _side(ask_path, offset=0.00012)
    ask_text = ask_path.read_text()
    ask_path.write_text(ask_text.replace("1699999200000,", "1699999260000,", 1))
    with pytest.raises(ValueError, match="timestamp mismatch"):
        aggregate(read_side(bid_path), read_side(ask_path), 0.0001)


def test_partial_m15_bucket_is_not_emitted(tmp_path: Path) -> None:
    bid_path, ask_path = tmp_path / "bid.csv", tmp_path / "ask.csv"
    _side(bid_path, offset=0.0)
    _side(ask_path, offset=0.00012)
    bid, ask = read_side(bid_path), read_side(ask_path)
    bid.pop(next(iter(bid)))
    ask.pop(next(iter(ask)))
    assert aggregate(bid, ask, 0.0001) == []
