#!/usr/bin/env python3
"""Stream a pair/month BID/ASK gap manifest and raw-file integrity audit."""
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
SCOPE_KEYS = ["both_sides_missing_minutes", "bid_only_missing_minutes", "ask_only_missing_minutes"]
RECON_KEYS = ["WEEKDAY_DAILY_ROLLOVER", "OTHER_EXPANDED_ONLY_CALENDAR_BOUNDARY",
              "PARTIAL_FIRST_LAST_M15_COVERAGE_EDGE", "PLANNER_ONLY_WITHIN_OBSERVED_COVERAGE"]


def read_stamps(path: Path) -> tuple[set[int], Counter]:
    """Return aligned M1 stamps plus explicit row-quality counters."""
    stamps: set[int] = set()
    stats = Counter()
    with path.open(newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        if not reader.fieldnames or "timestamp" not in reader.fieldnames:
            stats["missing_timestamp_header"] += 1
            return stamps, stats
        for row in reader:
            stats["data_rows"] += 1
            try:
                stamp = int(row.get("timestamp"))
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
        "pair": pair, "month": month,
        "start_utc": datetime.fromtimestamp(start / 1000, tz=timezone.utc).isoformat(),
        "end_utc": datetime.fromtimestamp(end / 1000, tz=timezone.utc).isoformat(),
        "missing_minutes": len(run),
        "both_sides_missing_minutes": sum(bool(x[1]) for x in run),
        "bid_only_missing_minutes": sum(bool(x[2]) for x in run),
        "ask_only_missing_minutes": sum(bool(x[3]) for x in run),
        "calendar_class": run[0][4], "recovery_disposition": run[0][5],
    }


def main() -> int:
    errors = 0
    quality = Counter()
    quality_by_pair_month = []
    manifest_rows = 0
    planner_scope = Counter()
    expanded_scope = Counter()
    totals = Counter()
    delta_buckets = Counter()
    pair_month_delta = Counter()
    quality_rows = coverage_rows = 0
    overlap_total = expanded_only_total = planner_only_total = 0
    output_handle = OUTPUT.open("w", newline="", encoding="utf-8") if OUTPUT else sys.stdout
    try:
        writer = csv.DictWriter(output_handle, fieldnames=FIELDS)
        writer.writeheader()
        for pair in PAIRS:
            for month in MONTHS:
                quality_rows += 1
                folder = ROOT / pair / month
                bids = sorted((folder / "bid").glob("*.csv"))
                asks = sorted((folder / "ask").glob("*.csv"))
                pair_quality = Counter()
                if len(bids) != 1 or len(asks) != 1:
                    print(f"ERROR {pair} {month}: expected one BID and one ASK CSV; found {len(bids)}/{len(asks)}", file=sys.stderr)
                    errors += 1
                    continue

                bid, bid_stats = read_stamps(bids[0])
                ask, ask_stats = read_stamps(asks[0])
                pair_quality.update({f"bid_{k}": v for k, v in bid_stats.items()})
                pair_quality.update({f"ask_{k}": v for k, v in ask_stats.items()})
                quality.update(pair_quality)
                quality_by_pair_month.append(pair_quality)
                observed = bid | ask
                if not observed:
                    print(f"ERROR {pair} {month}: no parseable aligned raw timestamps", file=sys.stderr)
                    errors += 1
                    continue

                coverage_rows += 1
                lo = (min(observed) // M1_MS) * M1_MS
                hi = (max(observed) // M1_MS) * M1_MS
                lo15 = (min(observed) // M15_MS) * M15_MS
                hi15 = (max(observed) // M15_MS) * M15_MS

                # Pair/month-local maps preserve exact legacy scope reconciliation
                # without retaining millions of tuple keys across the full universe.
                planner_minutes = {}
                for bucket in range(lo15, hi15 + M15_MS, M15_MS):
                    if not fx_market_open(bucket // 1000):
                        continue
                    for stamp in range(bucket, bucket + M15_MS, M1_MS):
                        in_bid, in_ask = stamp in bid, stamp in ask
                        if in_bid and in_ask:
                            continue
                        kind = ("both_sides_missing_minutes" if not in_bid and not in_ask
                                else "bid_only_missing_minutes" if not in_bid else "ask_only_missing_minutes")
                        planner_scope[kind] += 1
                        planner_minutes[stamp] = kind

                missing = []
                expanded_minutes = {}
                for stamp in range(lo, hi + M1_MS, M1_MS):
                    ny = datetime.fromtimestamp(stamp / 1000, tz=timezone.utc).astimezone(NY)
                    daily_rollover = ny.weekday() < 4 and ny.hour == 17 and ny.minute < 15
                    if not fx_market_open(stamp // 1000) and not daily_rollover:
                        continue
                    in_bid, in_ask = stamp in bid, stamp in ask
                    if in_bid and in_ask:
                        continue
                    kind = ("both_sides_missing_minutes" if not in_bid and not in_ask
                            else "bid_only_missing_minutes" if not in_bid else "ask_only_missing_minutes")
                    expanded_scope[kind] += 1
                    expanded_minutes[stamp] = kind
                    cal, disposition = classify(stamp)
                    missing.append((stamp, kind == "both_sides_missing_minutes",
                                    kind == "bid_only_missing_minutes",
                                    kind == "ask_only_missing_minutes", cal, disposition))

                run = []
                for item in missing:
                    if run and (item[0] != run[-1][0] + M1_MS or item[4:] != run[-1][4:]):
                        row = make_row(pair, month, run)
                        writer.writerow(row)
                        manifest_rows += 1
                        totals[str(row["calendar_class"])] += int(row["missing_minutes"])
                        run = []
                    run.append(item)
                if run:
                    row = make_row(pair, month, run)
                    writer.writerow(row)
                    manifest_rows += 1
                    totals[str(row["calendar_class"])] += int(row["missing_minutes"])

                planner_keys, expanded_keys = set(planner_minutes), set(expanded_minutes)
                overlap_total += len(planner_keys & expanded_keys)
                expanded_only = expanded_keys - planner_keys
                planner_only = planner_keys - expanded_keys
                expanded_only_total += len(expanded_only)
                planner_only_total += len(planner_only)
                for stamp in expanded_only:
                    ny = datetime.fromtimestamp(stamp / 1000, tz=timezone.utc).astimezone(NY)
                    bucket = ("WEEKDAY_DAILY_ROLLOVER" if ny.weekday() < 4 and ny.hour == 17 and ny.minute < 15
                              else "OTHER_EXPANDED_ONLY_CALENDAR_BOUNDARY")
                    delta_buckets[bucket] += 1
                    pair_month_delta[(pair, month, bucket)] += 1
                for stamp in planner_only:
                    bucket = planner_only_coverage_class(stamp, lo, hi)
                    delta_buckets[bucket] += 1
                    pair_month_delta[(pair, month, bucket)] += 1
                print(f"PROGRESS {pair} {month} planner={len(planner_keys)} expanded={len(expanded_keys)} rows={len(missing)}", file=sys.stderr)
                del bid, ask, observed, planner_minutes, expanded_minutes, planner_keys, expanded_keys, expanded_only, planner_only

    finally:
        if OUTPUT:
            output_handle.close()

    planner_total = sum(planner_scope.values())
    expanded_total = sum(expanded_scope.values())
    quality_keys = ["bid_data_rows", "bid_accepted_timestamp_rows", "bid_invalid_timestamp_rows", "bid_off_minute_rows", "bid_duplicate_timestamp_rows", "bid_missing_timestamp_header", "ask_data_rows", "ask_accepted_timestamp_rows", "ask_invalid_timestamp_rows", "ask_off_minute_rows", "ask_duplicate_timestamp_rows", "ask_missing_timestamp_header"]
    print("RAW_FILE_QUALITY " + " ".join(f"{k}={quality.get(k, 0)}" for k in quality_keys), file=sys.stderr)
    print("PLANNER_SCOPE " + " ".join(f"{k}={planner_scope.get(k, 0)}" for k in SCOPE_KEYS) + f" total={planner_total}", file=sys.stderr)
    print("EXPANDED_REVIEW_SCOPE " + " ".join(f"{k}={expanded_scope.get(k, 0)}" for k in SCOPE_KEYS) + f" total={expanded_total}", file=sys.stderr)
    print("SCOPE_RECONCILIATION " + " ".join(f"{k}={delta_buckets.get(k, 0)}" for k in RECON_KEYS) + f" expanded_only={expanded_only_total} planner_only={planner_only_total} net_delta={expanded_only_total-planner_only_total}", file=sys.stderr)
    print(f"SCOPE_RECONCILIATION_ASSERT net_delta={expanded_only_total-planner_only_total} expected_delta={expanded_total-planner_total} overlap={overlap_total} duplicate_classifications={sum(delta_buckets.values())-(expanded_only_total+planner_only_total)}", file=sys.stderr)
    print(f"SCOPE_DELTA expanded_minus_planner={expanded_total-planner_total}", file=sys.stderr)
    print("MANIFEST_SUMMARY " + " ".join(f"{key}={value}" for key, value in sorted(totals.items())), file=sys.stderr)
    print(f"MANIFEST_ROWS={manifest_rows} INPUT_ERRORS={errors}", file=sys.stderr)
    print("NOTE: Missing M1 observations are not proof of a provider outage or tradeable price. Verify Dukascopy instrument-specific session/tick rules before refetching.", file=sys.stderr)

    quality_defects = sum(v for k, v in quality.items()
                          if k.endswith(("invalid_timestamp_rows", "off_minute_rows", "duplicate_timestamp_rows", "missing_timestamp_header")))
    expected = len(PAIRS) * len(MONTHS)
    quality_sum_ok = all(\n        sum(stats.get(key, 0) for stats in quality_by_pair_month) == quality.get(key, 0)\n        for key in quality_keys\n    )
    planner_side_sum = sum(planner_scope.get(k, 0) for k in SCOPE_KEYS)
    expanded_side_sum = sum(expanded_scope.get(k, 0) for k in SCOPE_KEYS)
    reconciliation_ok = (
        expanded_only_total - planner_only_total == expanded_total - planner_total
        and sum(delta_buckets.values()) == expanded_only_total + planner_only_total
        and sum(pair_month_delta.values()) == expanded_only_total + planner_only_total
        and overlap_total + expanded_only_total == expanded_total
        and overlap_total + planner_only_total == planner_total
    )
    complete = quality_rows == expected and coverage_rows == expected
    print(f"FINAL_AUDIT expected_pair_months={expected} quality_pair_month_rows={quality_rows} coverage_pair_month_rows={coverage_rows} quality_aggregate_reconciles={int(quality_sum_ok)} planner_scope_reconciles={int(planner_side_sum == planner_total)} pair_month_delta_rows={len(pair_month_delta)} pair_month_delta_total={sum(pair_month_delta.values())} rollover_delta={delta_buckets.get('WEEKDAY_DAILY_ROLLOVER', 0)} coverage_edge_delta={delta_buckets.get('PARTIAL_FIRST_LAST_M15_COVERAGE_EDGE', 0)} other_delta={delta_buckets.get('OTHER_EXPANDED_ONLY_CALENDAR_BOUNDARY', 0)} within_coverage_planner_only={delta_buckets.get('PLANNER_ONLY_WITHIN_OBSERVED_COVERAGE', 0)} reconciliation_ok={int(reconciliation_ok)} quality_defects={quality_defects} input_errors={errors} complete={int(complete)}", file=sys.stderr)
    return 2 if errors or quality_defects or not quality_sum_ok or not reconciliation_ok or planner_side_sum != planner_total or expanded_side_sum != expanded_total or not complete else 0


if __name__ == "__main__":
    raise SystemExit(main())
