"""UTC-aligned cadence for higher-timeframe research-only scans."""
from datetime import datetime, timezone


def due_research_timeframes(now: datetime) -> tuple[str, ...]:
    """Return M5 every five minutes and M15 every fifteen minutes.

    The M1 worker is already invoked once per minute, so this avoids a
    separate scheduler while keeping higher-timeframe scans cadence-aligned.
    """
    if not isinstance(now, datetime):
        raise TypeError("now must be a datetime")
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    minute = now.astimezone(timezone.utc).minute
    due = []
    if minute % 5 == 0:
        due.append("M5")
    if minute % 15 == 0:
        due.append("M15")
    return tuple(due)
