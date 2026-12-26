import csv
import tempfile
import unittest
from pathlib import Path

from tools.aggregate_dukascopy_ticks_to_m15 import aggregate_ticks


class DukascopyTickAggregationTests(unittest.TestCase):
    def test_aggregates_bid_ohlc_and_p90_spread(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "ticks.csv"
            output = root / "m15.csv"
            source.write_text(
                "timestamp,askPrice,bidPrice,askVolume,bidVolume\n"
                "1798761600000,1.10010,1.10000,1,1\n"
                "1798761601000,1.10030,1.10010,1,1\n"
                "1798761602000,1.10020,1.10005,1,1\n"
                "1798762500000,1.10040,1.10020,1,1\n"
                "bad,1.1,1.0,1,1\n",
                encoding="utf-8",
            )
            result = aggregate_ticks(source, "EURUSD", output)
            self.assertEqual(result["tick_rows_received"], 5)
            self.assertEqual(result["valid_ticks"], 4)
            self.assertEqual(result["rejected_ticks"], 1)
            with output.open(encoding="utf-8", newline="") as handle:
                rows = list(csv.DictReader(handle))
            self.assertEqual(len(rows), 2)
            self.assertEqual(float(rows[0]["open"]), 1.1)
            self.assertEqual(float(rows[0]["high"]), 1.1001)
            self.assertGreater(float(rows[0]["spread_pips"]), 0)

    def test_uses_jpy_pip_size(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, output = root / "ticks.csv", root / "m15.csv"
            source.write_text(
                "timestamp,askPrice,bidPrice\n"
                "1798761600000,150.010,150.000\n",
                encoding="utf-8",
            )
            aggregate_ticks(source, "USDJPY", output)
            with output.open(encoding="utf-8", newline="") as handle:
                row = next(csv.DictReader(handle))
            self.assertAlmostEqual(float(row["spread_pips"]), 1.0)


if __name__ == "__main__":
    unittest.main()
