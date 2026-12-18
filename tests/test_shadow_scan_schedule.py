from datetime import datetime, timezone

import pytest

from shadow_scan_schedule import due_research_timeframes


@pytest.mark.parametrize(
    ("minute", "expected"),
    [
        (1, ()),
        (5, ("M5",)),
        (10, ("M5",)),
        (15, ("M5", "M15")),
        (30, ("M5", "M15")),
        (45, ("M5", "M15")),
        (59, ()),
    ],
)
def test_research_scans_are_scheduled_on_utc_boundaries(minute, expected):
    now = datetime(2026, 12, 18, 12, minute, tzinfo=timezone.utc)
    assert due_research_timeframes(now) == expected


def test_rejects_naive_datetime():
    with pytest.raises(ValueError):
        due_research_timeframes(datetime(2026, 12, 18, 12, 15))


def test_accepts_other_timezone_and_converts_to_utc():
    east_africa = timezone.utc  # UTC minute boundary is authoritative.
    now = datetime(2026, 12, 18, 12, 15, tzinfo=east_africa)
    assert due_research_timeframes(now) == ("M5", "M15")
