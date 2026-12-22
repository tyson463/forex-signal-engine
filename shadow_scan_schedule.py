"""Elapsed-time cadence for higher-timeframe research-only scans."""
from datetime import datetime, timedelta, timezone
from collections.abc import Mapping


_PERIOD_INTERVALS = {
    "M5": timedelta(minutes=5),
    "M15": timedelta(minutes=15),
    "H1": timedelta(hours=1),
}


def due_research_timeframes(
    now: datetime,
    last_scanned_at: Mapping[str, datetime | None] | None = None,
) -> tuple[str, ...]:
    """Return research periods whose last successful persisted scan is overdue.

    Scheduling from elapsed time, rather than the current minute number,
    prevents slow or slightly delayed M1 requests from missing a boundary.
    A missing persisted scan is immediately due. These periods remain
    research-only; this helper never enables execution.
    """
    if not isinstance(now, datetime):
        raise TypeError("now must be a datetime")
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    current = now.astimezone(timezone.utc)
    previous = last_scanned_at or {}
    due = []
    for period, interval in _PERIOD_INTERVALS.items():
        last = previous.get(period)
        if last is None:
            due.append(period)
            continue
        if not isinstance(last, datetime) or last.tzinfo is None or last.utcoffset() is None:
            raise ValueError(f"last scan for {period} must be timezone-aware")
        elapsed = current - last.astimezone(timezone.utc)
        if elapsed >= interval:
            due.append(period)
    return tuple(due)
