from datetime import datetime, timedelta, timezone

import pytest

from shadow_scan_schedule import due_research_timeframes


UTC = timezone.utc
NOW = datetime(2026, 12, 18, 12, 30, 7, tzinfo=UTC)


def test_missing_history_schedules_both_research_periods():
    assert due_research_timeframes(NOW) == ("M5", "M15", "H1")


def test_only_overdue_periods_are_scheduled():
    last = {
        "M5": NOW - timedelta(minutes=4, seconds=59),
        "M15": NOW - timedelta(minutes=15),
        "H1": NOW - timedelta(minutes=59, seconds=59),
    }
    assert due_research_timeframes(NOW, last) == ("M15",)


def test_both_periods_schedule_after_long_delay():
    last = {
        "M5": NOW - timedelta(minutes=5),
        "M15": NOW - timedelta(minutes=15),
        "H1": NOW - timedelta(hours=1),
    }
    assert due_research_timeframes(NOW, last) == ("M5", "M15", "H1")


def test_recent_scans_do_not_schedule_early():
    last = {
        "M5": NOW - timedelta(minutes=1),
        "M15": NOW - timedelta(minutes=10),
        "H1": NOW - timedelta(minutes=30),
    }
    assert due_research_timeframes(NOW, last) == ()


def test_utc_conversion_is_respected():
    last = {
        "M5": NOW.astimezone(timezone(timedelta(hours=3))) - timedelta(minutes=5),
        "M15": NOW - timedelta(minutes=1),
        "H1": NOW - timedelta(minutes=30),
    }
    assert due_research_timeframes(NOW, last) == ("M5",)


def test_rejects_naive_current_time():
    with pytest.raises(ValueError):
        due_research_timeframes(datetime(2026, 12, 18, 12, 15))


def test_rejects_naive_previous_scan_time():
    with pytest.raises(ValueError):
        due_research_timeframes(NOW, {"M5": datetime(2026, 12, 18, 12, 0)})
