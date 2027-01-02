import csv
from pathlib import Path

import pytest

from dukascopy_historical_quotes import (
    DukascopyDataError,
    parse_dukascopy_tick_files,
)


def _write_ticks(path: Path, rows):
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(("timestamp", "askPrice", "bidPrice", "askVolume", "bidVolume"))
        writer.writerows(rows)


def test_dukascopy_parser_accepts_verified_paired_ticks_and_reports_provenance(tmp_path):
    path = tmp_path / "EURUSD.csv"
    rows = [
        (1_800_000_000_000 + index * 1000, 1.10020 + (index % 4) * 0.00001, 1.10000)
        for index in range(600)
    ]
    _write_ticks(path, rows)

    result = parse_dukascopy_tick_files(
        [path], symbol="EURUSD", pip_size=0.0001,
        from_timestamp_ms=1_800_000_000_000,
        to_timestamp_ms=1_800_001_000_000,
        minimum_paired_quotes=500,
        reference_price_min=1.09, reference_price_max=1.12,
    )

    assert result["source"] == "historical_dukascopy_bid_ask_ticks"
    assert result["provider"] == "Dukascopy"
    assert result["provider_download_complete"] is True
    assert result["history_exhaustion_verified"] is True
    assert result["paired_quote_count"] == 600
    assert result["spread_distribution"]["overall"]["sample_count"] == 600
    assert result["orders_submitted"] is False
    assert len(result["source_file_sha256"]) == 64


def test_dukascopy_parser_rejects_bad_and_out_of_range_ticks(tmp_path):
    path = tmp_path / "AUDJPY.csv"
    rows = [
        (1_800_000_000_000 + index * 1000, 150.002, 150.000)
        for index in range(500)
    ]
    rows.extend([
        (1_800_000_600_000, 0.001, 0.0005),
        (1_800_000_601_000, 150.000, 150.001),
        (1_900_000_000_000, 150.002, 150.000),
    ])
    _write_ticks(path, rows)

    result = parse_dukascopy_tick_files(
        [path], symbol="AUDJPY", pip_size=0.01,
        from_timestamp_ms=1_800_000_000_000,
        to_timestamp_ms=1_800_001_000_000,
        minimum_paired_quotes=500,
        reference_price_min=149.0, reference_price_max=151.0,
    )
    assert result["paired_quote_count"] == 500
    assert result["tick_count_seen"] == 503
    assert result["tick_count_rejected_price_guard"] >= 2
    assert result["spread_distribution"]["overall"]["p90"] == pytest.approx(0.2)


def test_dukascopy_parser_fails_closed_below_500_paired_quotes(tmp_path):
    path = tmp_path / "GBPUSD.csv"
    _write_ticks(
        path,
        [(1_800_000_000_000 + i * 1000, 1.2502, 1.2500) for i in range(499)],
    )
    with pytest.raises(DukascopyDataError, match="499/500"):
        parse_dukascopy_tick_files(
            [path], symbol="GBPUSD", pip_size=0.0001,
            from_timestamp_ms=1_800_000_000_000,
            to_timestamp_ms=1_800_001_000_000,
            minimum_paired_quotes=500,
        )
