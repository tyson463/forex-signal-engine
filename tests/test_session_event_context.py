import pytest

from session_event_context import assess_session_event_context


def test_marks_relevant_high_impact_event_window():
    now = 1_800_000_000
    result = assess_session_event_context(
        timestamp_utc=now,
        symbol="EURUSD",
        session_windows=[{"name": "LONDON", "start_minute_utc": 420, "end_minute_utc": 960}],
        events=[{"timestamp_utc": now + 10 * 60, "currency": "EUR",
                 "impact": "HIGH", "event_id": "calendar-1"}],
    )
    assert result["event_state"] == "HIGH_IMPACT_EVENT_WINDOW"
    assert result["relevant_high_impact_events"][0]["minutes_until"] == 10
    assert result["execution_enabled"] is False
    assert result["orders_submitted"] is False


def test_ignores_unrelated_currency_and_low_impact_events():
    now = 1_800_000_000
    result = assess_session_event_context(
        timestamp_utc=now, symbol="GBPUSD", session_windows=[],
        events=[
            {"timestamp_utc": now, "currency": "EUR", "impact": "HIGH"},
            {"timestamp_utc": now, "currency": "USD", "impact": "LOW"},
        ],
    )
    assert result["event_state"] == "NO_RELEVANT_HIGH_IMPACT_EVENT_IN_WINDOW"
    assert result["relevant_high_impact_events"] == []


def test_detects_session_overlap_and_overnight_window():
    result = assess_session_event_context(
        timestamp_utc=1_800_000_000 - 7 * 3600,
        symbol="USDJPY",
        session_windows=[
            {"name": "ASIA", "start_minute_utc": 1320, "end_minute_utc": 180},
            {"name": "SYDNEY", "start_minute_utc": 1380, "end_minute_utc": 240},
        ],
        events=[],
    )
    assert result["session_overlap"] is True
    assert result["active_sessions"] == ["ASIA", "SYDNEY"]


def test_missing_or_invalid_calendar_is_not_silently_accepted():
    with pytest.raises(ValueError, match="finite"):
        assess_session_event_context(
            timestamp_utc=float("nan"), symbol="EURUSD",
            session_windows=[], events=[],
        )
    with pytest.raises(ValueError, match="impact"):
        assess_session_event_context(
            timestamp_utc=1_800_000_000, symbol="EURUSD",
            session_windows=[],
            events=[{"timestamp_utc": 1_800_000_000, "currency": "EUR", "impact": "UNKNOWN"}],
        )
