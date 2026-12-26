"""Calendar-aware missing M15 bar counting for the FX trading week."""
from __future__ import annotations

from datetime import datetime, timezone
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


def count_missing_m15_bars(previous_timestamp: int, next_timestamp: int) -> int:
    """Count expected missing M15 starts between two observed candle starts."""
    delta = int(next_timestamp) - int(previous_timestamp)
    if delta <= M15_SECONDS:
        return 0
    if delta % M15_SECONDS:
        raise ValueError("M15 candle timestamps are not aligned to the same interval")
    return sum(
        1 for timestamp in range(
            int(previous_timestamp) + M15_SECONDS,
            int(next_timestamp),
            M15_SECONDS,
        )
        if fx_market_open(timestamp)
    )


def planner_only_coverage_class(stamp_ms: int, first_observed_ms: int, last_observed_ms: int) -> str:
    """Classify planner-only timestamps against inclusive observed M1 bounds."""
    if stamp_ms < first_observed_ms or stamp_ms > last_observed_ms:
        return "PARTIAL_FIRST_LAST_M15_COVERAGE_EDGE"
    return "PLANNER_ONLY_WITHIN_OBSERVED_COVERAGE"
