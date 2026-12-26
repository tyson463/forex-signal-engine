#!/usr/bin/env python3
"""Read-only pair-specific missing BID/ASK M1 manifest and raw-file integrity audit."""
from __future__ import annotations

import csv
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from research_market_calendar import fx_market_open, planner_only_coverage_class

ROOT = Path(sys.argv[1]).expanduser()
OUTPUT = Path(sys.argv[2]).expanduser() if len(sys.argv) > 2 else None
PAIRS = ["EURUSD", "GBPUSD", "USDJPY", "USDCHF", "AUDUSD", "USDCAD",
         "NZDUSD", "EURJPY", "GBPJPY", "EURGBP", "AUDJPY"]
MONTHS = [f"2026-{m:02d}" for m in range(3, 13)]
M1_MS = 60_000
M15_MS = 15 * M1_MS
NY = ZoneInfo("America/New_York")
FIELDS = ["pair", "month", "start_utc", "end_utc", "missing_minutes",
          "both_sides_missing_minutes", "bid_only_missing_minutes",
          "ask_only_missing_minutes", "calendar_class", "recovery_disposition"]


def read_stamps(path: Path) -> tuple[set[int], Counter]:
    """Return aligned M1 stamps plus explicit row-quality counters; never silently hide defects."""
    stamps: set[int] = set()
    stats = Counter()
    with path.open(newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        if not reader.fieldnames or "timestamp" not in reader.fieldnames:
            stats["missing_timestamp_header"] += 1
            return stamps, stats
        for row in reader:
            stats["data_rows"] += 1
            raw = row.get("timestamp")
            try:
                stamp = int(raw)
            except (TypeError, ValueError):
                stats["invalid_timestamp_rows"] += 1
                continue
            if stamp % M1_MS:
                stats["off_minute_rows"] += 1
                continue
            if stamp in stamps:
                stats["duplicate_timestamp_rows"] += 1
            stamps.add(stamp)
            stats["accepted_timestamp_rows"] += 1
    return stamps, stats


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


def make_row(pair: str, month: str, run: list[tuple]) -> dict[str, str | int]:
    start, end = run[0][0], run[-1][0]
    return {
        "pair": pair,
        "month": month,
        "start_utc": datetime.fromtimestamp(start / 1000, tz=timezone.utc).isoformat(),
        "end_utc": datetime.fromtimestamp(end / 1000, tz=timezone.utc).isoformat(),
        "missing_minutes": len(run),
        "both_sides_missing_minutes": sum(1 for item in run if item[1]),
        "bid_only_missing_minutes": sum(1 for item in run if item[2]),
        "ask_only_missing_minutes": sum(1 for item in run if item[3]),
        "calendar_class": run[0][4],
        "recovery_disposition": run[0][5],
    }


def main() -> int:
    rows: list[dict[str, str | int]] = []
    errors = 0
    quality = Counter()
    quality_by_pair_month = {}
    planner_scope = Counter()
    expanded_scope = Counter()
    planner_minutes = {}
    expanded_minutes = {}
    coverage_bounds = {}

    for pair in PAIRS:
        for month in MONTHS:
            folder = ROOT / pair / month
            bids = sorted((folder / "bid").glob("*.csv"))
            asks = sorted((folder / "ask").glob("*.csv"))
            pair_quality = Counter()
            if len(bids) != 1 or len(asks) != 1:
                quality_by_pair_month[(pair, month)] = pair_quality
                print(f"ERROR {pair} {month}: expected one BID and one ASK CSV; found {len(bids)}/{len(asks)}", file=sys.stderr)
                errors += 1
                continue

            bid, bid_stats = read_stamps(bids[0])
            ask, ask_stats = read_stamps(asks[0])
            pair_quality.update({f"bid_{k}": v for k, v in bid_stats.items()})
            pair_quality.update({f"ask_{k}": v for k, v in ask_stats.items()})
            quality_by_pair_month[(pair, month)] = pair_quality
            quality.update(pair_quality)
            observed = bid | ask
            if not observed:
                print(f"ERROR {pair} {month}: no parseable aligned raw timestamps", file=sys.stderr)
                errors += 1
                continue

            lo = (min(observed) // M1_MS) * M1_MS
            hi = (max(observed) // M1_MS) * M1_MS
            coverage_bounds[(pair, month)] = (lo, hi)

            # Exact legacy planner scope: full M15 buckets selected by bucket-start calendar.
            lo15 = (min(observed) // M15_MS) * M15_MS
            hi15 = (max(observed) // M15_MS) * M15_MS
            for bucket in range(lo15, hi15 + M15_MS, M15_MS):
                if not fx_market_open(bucket // 1000):
                    continue
                for stamp in range(bucket, bucket + M15_MS, M1_MS):
                    if stamp not in bid or stamp not in ask:
                        planner_scope["both_sides_missing_minutes"] += int(stamp not in bid and stamp not in ask)
                        planner_scope["bid_only_missing_minutes"] += int(stamp not in bid and stamp in ask)
                        planner_scope["ask_only_missing_minutes"] += int(stamp in bid and stamp not in ask)
                        if stamp not in bid or stamp not in ask:
                            kind = "both_sides_missing_minutes" if stamp not in bid and stamp not in ask else ("bid_only_missing_minutes" if stamp not in bid else "ask_only_missing_minutes")
                            planner_minutes[(pair, month, stamp)] = kind

            # Expanded calendar-review scope includes rollover and session/holiday boundary minutes.
            missing = []
            for stamp in range(lo, hi + M1_MS, M1_MS):
                ny = datetime.fromtimestamp(stamp / 1000, tz=timezone.utc).astimezone(NY)
                is_daily_rollover = ny.weekday() < 4 and ny.hour == 17 and ny.minute < 15
                if not fx_market_open(stamp // 1000) and not is_daily_rollover:
                    continue
                in_bid, in_ask = stamp in bid, stamp in ask
                if in_bid and in_ask:
                    continue
                expanded_scope["both_sides_missing_minutes"] += int(not in_bid and not in_ask)
                expanded_scope["bid_only_missing_minutes"] += int(not in_bid and in_ask)
                expanded_scope["ask_only_missing_minutes"] += int(in_bid and not in_ask)
                kind = "both_sides_missing_minutes" if not in_bid and not in_ask else ("bid_only_missing_minutes" if not in_bid else "ask_only_missing_minutes")
                expanded_minutes[(pair, month, stamp)] = kind
                calendar_class, disposition = classify(stamp)
                missing.append((stamp, not in_bid and not in_ask,
                                not in_bid and in_ask, in_bid and not in_ask,
                                calendar_class, disposition))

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

    planner_total = sum(planner_scope.values())
    expanded_total = sum(expanded_scope.values())
    quality_keys = ["bid_data_rows", "bid_accepted_timestamp_rows", "bid_invalid_timestamp_rows", "bid_off_minute_rows", "bid_duplicate_timestamp_rows", "bid_missing_timestamp_header", "ask_data_rows", "ask_accepted_timestamp_rows", "ask_invalid_timestamp_rows", "ask_off_minute_rows", "ask_duplicate_timestamp_rows", "ask_missing_timestamp_header"]
    print("RAW_FILE_QUALITY " + " ".join(f"{k}={quality.get(k, 0)}" for k in quality_keys), file=sys.stderr)
    print("RAW_FILE_QUALITY_PAIR_MONTH_BEGIN", file=sys.stderr)
    for (pair, month), stats in sorted(quality_by_pair_month.items()):
        print(f"RAW_FILE_QUALITY_PAIR_MONTH pair={pair} month={month} " + " ".join(f"{k}={stats.get(k, 0)}" for k in quality_keys), file=sys.stderr)
    print("RAW_FILE_QUALITY_PAIR_MONTH_END", file=sys.stderr)
    scope_keys = ["both_sides_missing_minutes", "bid_only_missing_minutes", "ask_only_missing_minutes"]
    print("PLANNER_SCOPE " + " ".join(f"{k}={planner_scope.get(k, 0)}" for k in scope_keys) + f" total={planner_total}", file=sys.stderr)
    print("EXPANDED_REVIEW_SCOPE " + " ".join(f"{k}={expanded_scope.get(k, 0)}" for k in scope_keys) + f" total={expanded_total}", file=sys.stderr)
    planner_keys, expanded_keys = set(planner_minutes), set(expanded_minutes)
    expanded_only, planner_only = expanded_keys - planner_keys, planner_keys - expanded_keys
    delta_buckets, side_buckets, pair_month_delta = Counter(), Counter(), Counter()
    for key in expanded_only:
        pair, month, stamp = key
        ny = datetime.fromtimestamp(stamp / 1000, tz=timezone.utc).astimezone(NY)
        bucket = "WEEKDAY_DAILY_ROLLOVER" if ny.weekday() < 4 and ny.hour == 17 and ny.minute < 15 else "OTHER_EXPANDED_ONLY_CALENDAR_BOUNDARY"
        delta_buckets[bucket] += 1
        pair_month_delta[(pair, month, bucket)] += 1
        side_buckets[(bucket, expanded_minutes[key])] += 1
    for key in planner_only:
        pair, month, stamp = key
        lo, hi = coverage_bounds[(pair, month)]
        bucket = planner_only_coverage_class(stamp, lo, hi)
        delta_buckets[bucket] += 1
        pair_month_delta[(pair, month, bucket)] += 1
        side_buckets[(bucket, planner_minutes[key])] += 1
    print("SCOPE_RECONCILIATION " + " ".join(f"{k}={delta_buckets.get(k, 0)}" for k in ["WEEKDAY_DAILY_ROLLOVER", "OTHER_EXPANDED_ONLY_CALENDAR_BOUNDARY", "PARTIAL_FIRST_LAST_M15_COVERAGE_EDGE", "PLANNER_ONLY_WITHIN_OBSERVED_COVERAGE"]) + f" expanded_only={len(expanded_only)} planner_only={len(planner_only)} net_delta={len(expanded_only)-len(planner_only)}", file=sys.stderr)
    for (pair, month, bucket), count in sorted(pair_month_delta.items()):
        print(f"SCOPE_RECONCILIATION_PAIR_MONTH pair={pair} month={month} bucket={bucket} count={count}", file=sys.stderr)
    for (bucket, kind), count in sorted(side_buckets.items()):
        print(f"SCOPE_RECONCILIATION_SIDE bucket={bucket} {kind}={count}", file=sys.stderr)
    print(f"SCOPE_RECONCILIATION_ASSERT net_delta={len(expanded_only)-len(planner_only)} expected_delta={expanded_total-planner_total} overlap={len(planner_keys & expanded_keys)} duplicate_classifications={sum(delta_buckets.values())-(len(expanded_only)+len(planner_only))}", file=sys.stderr)
    for (pair, month), (lo, hi) in sorted(coverage_bounds.items()):
        print(f"OBSERVED_COVERAGE pair={pair} month={month} first_m1_utc={datetime.fromtimestamp(lo/1000,tz=timezone.utc).isoformat()} last_m1_utc={datetime.fromtimestamp(hi/1000,tz=timezone.utc).isoformat()}", file=sys.stderr)
    print(f"SCOPE_DELTA expanded_minus_planner={expanded_total - planner_total}", file=sys.stderr)
    print("MANIFEST_SUMMARY " + " ".join(f"{key}={value}" for key, value in sorted(totals.items())), file=sys.stderr)
    print(f"MANIFEST_ROWS={len(rows)} INPUT_ERRORS={errors}", file=sys.stderr)
    print("NOTE: Missing M1 observations are not proof of a provider outage or tradeable price. Verify Dukascopy instrument-specific session/tick rules before refetching.", file=sys.stderr)

    quality_defects = sum(v for k, v in quality.items()
                          if k.endswith(("invalid_timestamp_rows", "off_minute_rows", "duplicate_timestamp_rows", "missing_timestamp_header")))
    if quality_defects:
        print(f"RAW_DATA_QUALITY_DEFECTS={quality_defects}", file=sys.stderr)
    # Machine-checkable completeness: 11 pairs x 10 months, including zero-quality files.
    expected_pair_months = len(PAIRS) * len(MONTHS)
    quality_rows = len(quality_by_pair_month)
    coverage_rows = len(coverage_bounds)
    quality_sum_ok = all(
        sum(stats.get(key, 0) for stats in quality_by_pair_month.values()) == quality.get(key, 0)
        for key in quality_keys
    )
    planner_side_sum = sum(planner_scope.get(k, 0) for k in scope_keys)
    expanded_side_sum = sum(expanded_scope.get(k, 0) for k in scope_keys)
    scope_sets_ok = planner_side_sum == len(planner_keys) and expanded_side_sum == len(expanded_keys)
    pair_month_delta_sum = sum(pair_month_delta.values())
    reconciliation_ok = (
        (len(expanded_only) - len(planner_only)) == (expanded_total - planner_total)
        and sum(delta_buckets.values()) == len(expanded_only) + len(planner_only)
        and pair_month_delta_sum == len(expanded_only) + len(planner_only)
        and not (planner_keys & expanded_keys) is None
    )
    complete = quality_rows == expected_pair_months and coverage_rows == expected_pair_months
    print(
        "FINAL_AUDIT "
        f"expected_pair_months={expected_pair_months} quality_pair_month_rows={quality_rows} "
        f"coverage_pair_month_rows={coverage_rows} quality_aggregate_reconciles={int(quality_sum_ok)} "
        f"planner_scope_reconciles={int(scope_sets_ok)} pair_month_delta_rows={len(pair_month_delta)} "
        f"pair_month_delta_total={pair_month_delta_sum} reconciliation_ok={int(reconciliation_ok)} "
        f"quality_defects={quality_defects} input_errors={errors} complete={int(complete)}",
        file=sys.stderr,
    )
    return 2 if errors or quality_defects or not reconciliation_ok or not quality_sum_ok or not scope_sets_ok or not complete else 0


if __name__ == "__main__":
    raise SystemExit(main())
