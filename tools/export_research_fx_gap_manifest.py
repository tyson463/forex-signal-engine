#!/usr/bin/env python3
"""Export a read-only, pair-specific manifest of missing Dukascopy BID/ASK M1 minutes.

This tool does not download, modify, interpolate, aggregate, import, or trade.
It only identifies missing observations inside each pair/month's observed raw-data
coverage envelope and labels calendar windows for human/provider-hours review.
"""
from __future__ import annotations

import csv
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from research_market_calendar import fx_market_open

ROOT = Path(sys.argv[1]).expanduser()
OUTPUT = Path(sys.argv[2]).expanduser() if len(sys.argv) > 2 else None
PAIRS = ["EURUSD", "GBPUSD", "USDJPY", "USDCHF", "AUDUSD", "USDCAD",
         "NZDUSD", "EURJPY", "GBPJPY", "EURGBP", "AUDJPY"]
MONTHS = [f"2026-{m:02d}" for m in range(3, 13)]
M1_MS = 60_000
NY = ZoneInfo("America/New_York")
FIELDS = ["pair", "month", "start_utc", "end_utc", "missing_minutes",
          "both_sides_missing_minutes", "bid_only_missing_minutes",
          "ask_only_missing_minutes", "calendar_class", "recovery_disposition"]

def read_stamps(path: Path) -> set[int]:
    stamps: set[int] = set()
    with path.open(newline="", encoding="utf-8-sig") as handle:
        for row in csv.DictReader(handle):
            try:
                stamp = int(row["timestamp"])
                if stamp % M1_MS == 0:
                    stamps.add(stamp)
            except (KeyError, TypeError, ValueError):
                continue
    return stamps

def classify(stamp_ms: int) -> tuple[str, str]:
    dt = datetime.fromtimestamp(stamp_ms / 1000, tz=timezone.utc)
    ny = dt.astimezone(NY)
    if ny.month == 12 and ny.day in (24, 25):
        return ("CHRISTMAS_HOURS_REVIEW", "VERIFY_DUKASCOPY_HOLIDAY_HOURS")
    if ny.weekday() == 6 and ny.hour == 17 and ny.minute < 15:
        return ("SUNDAY_WEEKLY_OPEN_REVIEW", "VERIFY_PROVIDER_SESSION_OPEN")
    if ny.weekday() == 4 and (ny.hour > 16 or (ny.hour == 16 and ny.minute >= 45)):
        return ("FRIDAY_WEEKLY_CLOSE_REVIEW", "VERIFY_PROVIDER_SESSION_CLOSE")
    if ny.weekday() < 4 and ny.hour == 17 and ny.minute < 15:
        return ("DAILY_ROLLOVER_REVIEW", "VERIFY_PROVIDER_ROLLOVER_POLICY")
    if not fx_market_open(stamp_ms // 1000):
        return ("CALENDAR_CLOSED_OR_ROLLOVER", "DO_NOT_RECOVER_UNTIL_CALENDAR_VERIFIED")
    return ("OPEN_SESSION_GAP_REVIEW", "CANDIDATE_FOR_TARGETED_PROVIDER_REFETCH")

def main() -> int:
    rows: list[dict[str, str | int]] = []
    errors = 0
    for pair in PAIRS:
        for month in MONTHS:
            folder = ROOT / pair / month
            bids = sorted((folder / "bid").glob("*.csv"))
            asks = sorted((folder / "ask").glob("*.csv"))
            if len(bids) != 1 or len(asks) != 1:
                print(f"ERROR {pair} {month}: expected one BID and one ASK CSV; found {len(bids)}/{len(asks)}", file=sys.stderr)
                errors += 1
                continue
            bid, ask = read_stamps(bids[0]), read_stamps(asks[0])
            observed = bid | ask
            if not observed:
                print(f"ERROR {pair} {month}: no parseable raw timestamps", file=sys.stderr)
                errors += 1
                continue
            lo = (min(observed) // M1_MS) * M1_MS
            hi = (max(observed) // M1_MS) * M1_MS
            missing = []
            for stamp in range(lo, hi + M1_MS, M1_MS):
                ny = datetime.fromtimestamp(stamp / 1000, tz=timezone.utc).astimezone(NY)
                is_daily_rollover = ny.weekday() < 4 and ny.hour == 17 and ny.minute < 15
                if not fx_market_open(stamp // 1000) and not is_daily_rollover:
                    continue
                in_bid, in_ask = stamp in bid, stamp in ask
                if in_bid and in_ask:
                    continue
                calendar_class, disposition = classify(stamp)
                missing.append((stamp, not in_bid and not in_ask,
                                not in_bid and in_ask, in_bid and not in_ask,
                                calendar_class, disposition))
            # Group only adjacent missing minutes with identical calendar disposition.
            run = []
            for item in missing:
                if run and (item[0] != run[-1][0] + M1_MS or item[4:] != run[-1][4:]):
                    rows.append(make_row(pair, month, run))
                    run = []
                run.append(item)
            if run:
                rows.append(make_row(pair, month, run))

    handle = OUTPUT.open("w", newline="", encoding="utf-8") if OUTPUT else sys.stdout
    try:
        writer = csv.DictWriter(handle, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows(rows)
    finally:
        if OUTPUT:
            handle.close()

    totals = Counter()
    for row in rows:
        totals[str(row["calendar_class"])] += int(row["missing_minutes"])
    print("MANIFEST_SUMMARY " + " ".join(f"{key}={value}" for key, value in sorted(totals.items())), file=sys.stderr)
    print(f"MANIFEST_ROWS={len(rows)} INPUT_ERRORS={errors}", file=sys.stderr)
    print("NOTE: A missing M1 observation is not proof of a provider outage or a tradeable price. Verify Dukascopy instrument-specific session/tick rules before refetching.", file=sys.stderr)
    return 2 if errors else 0

def make_row(pair: str, month: str, run: list[tuple]) -> dict[str, str | int]:
    start, end = run[0][0], run[-1][0]
    dt_start = datetime.fromtimestamp(start / 1000, tz=timezone.utc)
    dt_end = datetime.fromtimestamp(end / 1000, tz=timezone.utc)
    return {
        "pair": pair,
        "month": month,
        "start_utc": dt_start.isoformat(),
        "end_utc": dt_end.isoformat(),
        "missing_minutes": len(run),
        "both_sides_missing_minutes": sum(1 for item in run if item[1]),
        "bid_only_missing_minutes": sum(1 for item in run if item[2]),
        "ask_only_missing_minutes": sum(1 for item in run if item[3]),
        "calendar_class": run[0][4],
        "recovery_disposition": run[0][5],
    }

if __name__ == "__main__":
    raise SystemExit(main())
