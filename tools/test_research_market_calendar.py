#!/usr/bin/env python3
"""Deterministic tests for FX calendar and observed-coverage boundaries."""
import unittest
from datetime import datetime, timezone
from research_market_calendar import fx_market_open, planner_only_coverage_class


def unix(iso: str) -> int:
    return int(datetime.fromisoformat(iso).replace(tzinfo=timezone.utc).timestamp())


class FxCalendarBoundaryTests(unittest.TestCase):
    def test_sunday_weekly_open_boundary(self):
        self.assertFalse(fx_market_open(unix("2026-06-07T20:59:00")))
        self.assertTrue(fx_market_open(unix("2026-06-07T21:00:00")))

    def test_weekday_daily_rollover_boundary(self):
        self.assertFalse(fx_market_open(unix("2026-06-08T21:00:00")))
        self.assertTrue(fx_market_open(unix("2026-06-08T21:15:00")))

    def test_friday_close_boundary(self):
        self.assertTrue(fx_market_open(unix("2026-06-12T20:59:00")))
        self.assertFalse(fx_market_open(unix("2026-06-12T21:00:00")))

    def test_saturday_closed(self):
        self.assertFalse(fx_market_open(unix("2026-06-13T12:00:00")))

    def test_first_and_last_observed_minute_edges(self):
        first, last = unix("2026-06-08T10:02:00") * 1000, unix("2026-06-08T10:47:00") * 1000
        self.assertEqual(planner_only_coverage_class(first - 60_000, first, last), "PARTIAL_FIRST_LAST_M15_COVERAGE_EDGE")
        self.assertEqual(planner_only_coverage_class(first, first, last), "PLANNER_ONLY_WITHIN_OBSERVED_COVERAGE")
        self.assertEqual(planner_only_coverage_class(last, first, last), "PLANNER_ONLY_WITHIN_OBSERVED_COVERAGE")
        self.assertEqual(planner_only_coverage_class(last + 60_000, first, last), "PARTIAL_FIRST_LAST_M15_COVERAGE_EDGE")


if __name__ == "__main__":
    unittest.main(verbosity=2)
