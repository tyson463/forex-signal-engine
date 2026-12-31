import importlib.util
import tempfile
import unittest
from pathlib import Path

MODULE_PATH = Path(__file__).resolve().parents[1] / "tools" / "import_research_m15_csv.py"
SPEC = importlib.util.spec_from_file_location("import_research_m15_csv", MODULE_PATH)
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


class ResearchM15CsvTests(unittest.TestCase):
    def write_csv(self, content):
        handle = tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=".csv", delete=False)
        handle.write(content)
        handle.close()
        self.addCleanup(lambda: Path(handle.name).unlink(missing_ok=True))
        return Path(handle.name)

    def test_valid_rows_and_duplicate_timestamp(self):
        path = self.write_csv(
            "symbol,timestamp,open,high,low,close,tick_volume,spread_pips\n"
            "EURUSD,2026-12-25T00:00:00Z,1.1,1.2,1.0,1.15,100,0.8\n"
            "EURUSD,2026-12-25T00:00:00Z,1.1,1.21,1.0,1.16,101,0.9\n"
            "GBPUSD,2026-12-25T00:15:00Z,1.2,1.3,1.1,1.25,,\n"
        )
        digest, rows, rejected, duplicates, rejected_by_symbol, duplicates_by_symbol = MODULE.read_rows(path)
        self.assertEqual(len(digest), 64)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rejected, 0)
        self.assertEqual(duplicates, 1)
        self.assertEqual(rows[0][3], 1.21)
        self.assertEqual(duplicates_by_symbol, {'EURUSD': 1})
        self.assertEqual(rejected_by_symbol, {})

    def test_rejects_bad_alignment_invalid_ohlc_and_timezone(self):
        path = self.write_csv(
            "symbol,timestamp,open,high,low,close\n"
            "EURUSD,2026-12-25T00:01:00Z,1,2,0.5,1.5\n"
            "EURUSD,2026-12-25T00:15:00Z,1,0.9,0.5,1.5\n"
            "EURUSD,2026-12-25T00:30:00,1,2,0.5,1.5\n"
        )
        _, rows, rejected, duplicates, rejected_by_symbol, duplicates_by_symbol = MODULE.read_rows(path)
        self.assertEqual(rows, [])
        self.assertEqual(rejected, 3)
        self.assertEqual(duplicates, 0)
        self.assertEqual(rejected_by_symbol, {'EURUSD': 3})

    def test_rejects_non_finite_prices(self):
        path = self.write_csv(
            "symbol,timestamp,open,high,low,close\n"
            "EURUSD,2026-12-25T00:00:00Z,nan,2,0.5,1.5\n"
        )
        _, rows, rejected, _, rejected_by_symbol, _ = MODULE.read_rows(path)
        self.assertEqual(rows, [])
        self.assertEqual(rejected, 1)
        self.assertEqual(rejected_by_symbol, {'EURUSD': 1})


if __name__ == "__main__":
    unittest.main()
