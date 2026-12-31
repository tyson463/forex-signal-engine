"""Calendar-aware missing M15 bar counting for the FX trading week."""
from __future__ import annotations

from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

NEW_YORK = ZoneInfo("America/New_York")
M15_SECONDS = 900


def fx_market_open(timestamp: int) -> bool:
    """Approximate spot-FX weekly hours using New York time and DST.

    Sunday opens at 17:00 New York; Friday closes at 17:00; Saturday is closed.
    The weekday 17:00-17:15 New York rollover interval is excluded. Public
    holidays are not modelled and may still appear as weekday data gaps.
    """
    local = datetime.fromtimestamp(int(timestamp), tz=timezone.utc).astimezone(NEW_YORK)
    weekday = local.weekday()  # Monday=0 ... Sunday=6
    minute_of_day = local.hour * 60 + local.minute
    if weekday == 5:
        return False
    if weekday == 6:
        return minute_of_day >= 17 * 60
    if weekday == 4 and minute_of_day >= 17 * 60:
        return False
    if weekday <= 3 and 17 * 60 <= minute_of_day < 17 * 60 + 15:
        return False
    return True


def _count_grid_points_between(lower: int, upper: int) -> int:
    """Count 15-minute UTC grid points strictly inside (lower, upper)."""
    first = (lower // M15_SECONDS + 1) * M15_SECONDS
    if first >= upper:
        return 0
    return (upper - 1 - first) // M15_SECONDS + 1


def count_missing_m15_bars(previous_timestamp: int, next_timestamp: int) -> int:
    """Count expected missing M15 starts, using DST-aware daily market windows.

    The former implementation converted every missing 15-minute timestamp
    through ZoneInfo. Large historical gaps therefore incurred one timezone
    conversion per missing bar. This version visits each New York calendar day
    and counts aligned UTC grid points arithmetically, preserving the exact
    Sunday-open, Friday-close, Saturday-closed and weekday-rollover rules.
    """
    previous_timestamp = int(previous_timestamp)
    next_timestamp = int(next_timestamp)
    delta = next_timestamp - previous_timestamp
    if delta <= M15_SECONDS:
        return 0
    if delta % M15_SECONDS:
        raise ValueError("M15 candle timestamps are not aligned to the same interval")

    first_day = datetime.fromtimestamp(
        previous_timestamp, tz=timezone.utc
    ).astimezone(NEW_YORK).date()
    last_day = datetime.fromtimestamp(
        next_timestamp, tz=timezone.utc
    ).astimezone(NEW_YORK).date()

    missing = 0
    current_day = first_day
    while current_day <= last_day:
        weekday = current_day.weekday()
        midnight = datetime.combine(current_day, time.min, tzinfo=NEW_YORK)
        next_midnight = datetime.combine(
            current_day + timedelta(days=1), time.min, tzinfo=NEW_YORK
        )
        day_start = int(midnight.timestamp())
        day_end = int(next_midnight.timestamp())

        if weekday == 6:  # Sunday: market opens at 17:00 New York.
            windows = ((int(datetime.combine(
                current_day, time(17, 0), tzinfo=NEW_YORK
            ).timestamp()), day_end),)
        elif weekday == 5:  # Saturday: closed.
            windows = ()
        elif weekday == 4:  # Friday: market closes at 17:00 New York.
            close = int(datetime.combine(
                current_day, time(17, 0), tzinfo=NEW_YORK
            ).timestamp())
            windows = ((day_start, close),)
        else:  # Monday-Thursday: exclude the 17:00-17:15 rollover.
            rollover_start = int(datetime.combine(
                current_day, time(17, 0), tzinfo=NEW_YORK
            ).timestamp())
            rollover_end = int(datetime.combine(
                current_day, time(17, 15), tzinfo=NEW_YORK
            ).timestamp())
            windows = (
                (day_start, rollover_start),
                (rollover_end, day_end),
            )

        for window_start, window_end in windows:
            # Include a market-window opening timestamp, but never re-count
            # the previous observed candle when it lies on that boundary.
            lower = max(previous_timestamp, window_start - 1)
            upper = min(next_timestamp, window_end)
            if lower < upper:
                missing += _count_grid_points_between(lower, upper)
        current_day += timedelta(days=1)

    return missing


def planner_only_coverage_class(stamp_ms: int, first_observed_ms: int, last_observed_ms: int) -> str:
    """Classify planner-only timestamps against inclusive observed M1 bounds."""
    if stamp_ms < first_observed_ms or stamp_ms > last_observed_ms:
        return "PARTIAL_FIRST_LAST_M15_COVERAGE_EDGE"
    return "PLANNER_ONLY_WITHIN_OBSERVED_COVERAGE"
