import unittest
from datetime import datetime, timedelta, timezone

from research_independent_history import build_independent_history


class IndependentHistoryAdapterTests(unittest.TestCase):
    def make_rows(self, count=45):
        start = datetime(2026, 12, 1, tzinfo=timezone.utc)
        rows = []
        for index in range(count):
            stamp = start + timedelta(minutes=15 * index)
            rows.append({
                "symbol": "EURUSD", "candle_at": stamp,
                "open": 1.1000, "high": 1.1010,
                "low": 1.0990, "close": 1.1005,
                "spread_pips": 0.7 + (index % 5) * 0.1,
            })
        return rows

    def test_builds_independent_history_and_spread_profile(self):
        history, pip_sizes, spreads, hourly, quality = build_independent_history(self.make_rows())
        item = history["history"]["EURUSD"]
        self.assertEqual(item["timeframe"], "M15")
        self.assertEqual(item["candle_count"], 45)
        self.assertEqual(item["segment_lengths"], [45])
        self.assertEqual(pip_sizes["EURUSD"], 0.0001)
        self.assertGreaterEqual(spreads["EURUSD"], 0.7)
        self.assertTrue(quality["EURUSD"]["eligible_for_costed_research"])
        self.assertIn("EURUSD", hourly)

    def test_splits_at_gaps_without_bridging(self):
        rows = self.make_rows()
        rows[25]["candle_at"] += timedelta(minutes=30)
        history, _, _, _, quality = build_independent_history(rows)
        item = history["history"]["EURUSD"]
        self.assertEqual(item["gap_count"], 1)
        self.assertEqual(item["segment_lengths"], [25, 20])
        self.assertEqual(quality["EURUSD"]["gap_count"], 1)

    def test_excludes_symbol_without_spread_observations(self):
        rows = self.make_rows()
        for row in rows:
            row["spread_pips"] = None
        with self.assertRaisesRegex(ValueError, "no symbols meet"):
            build_independent_history(rows)

    def test_rejects_non_finite_spread(self):
        rows = self.make_rows()
        rows[0]["spread_pips"] = float("nan")
        with self.assertRaisesRegex(ValueError, "invalid spread"):
            build_independent_history(rows)


if __name__ == "__main__":
    unittest.main()
