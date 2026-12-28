import unittest
from datetime import datetime, timedelta, timezone

from research_independent_history import load_independent_history


class FakeStreamingCursor:
    def __init__(self, rows):
        self.rows = rows
        self.offset = 0
        self.itersize = None
        self.fetch_sizes = []

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def execute(self, query):
        self.query = query

    def fetchmany(self, size):
        self.fetch_sizes.append(size)
        batch = self.rows[self.offset:self.offset + size]
        self.offset += len(batch)
        return batch


class FakeConnection:
    def __init__(self, rows):
        self.cursor_instance = FakeStreamingCursor(rows)
        self.cursor_name = None

    def cursor(self, name=None):
        self.cursor_name = name
        return self.cursor_instance


class IndependentHistoryStreamingTests(unittest.TestCase):
    def test_streams_batches_and_reports_progress(self):
        start = datetime(2026, 12, 1, tzinfo=timezone.utc)
        rows = [
            ("EURUSD", start + timedelta(minutes=15 * i),
             1.1, 1.101, 1.099, 1.1005, 0.8)
            for i in range(20)
        ]
        conn = FakeConnection(rows)
        progress = []

        result = load_independent_history(
            conn, batch_size=6, progress_callback=progress.append
        )

        self.assertEqual(conn.cursor_name, "independent_m15_history_stream")
        self.assertEqual(conn.cursor_instance.fetch_sizes, [6, 6, 6, 6, 6])
        self.assertEqual(progress, [6, 12, 18, 20])
        history, pip_sizes, spreads, _, quality = result
        self.assertEqual(history["history"]["EURUSD"]["candle_count"], 20)
        self.assertEqual(pip_sizes["EURUSD"], 0.0001)
        self.assertEqual(spreads["EURUSD"], 0.8)
        self.assertTrue(quality["EURUSD"]["eligible_for_costed_research"])

    def test_rejects_non_positive_batch_size(self):
        with self.assertRaisesRegex(ValueError, "batch_size must be positive"):
            load_independent_history(FakeConnection([]), batch_size=0)


if __name__ == "__main__":
    unittest.main()
