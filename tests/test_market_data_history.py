import importlib.util
import unittest
from pathlib import Path
from unittest.mock import patch

PATH = Path(__file__).resolve().parents[1] / "market_data.py"
SPEC = importlib.util.spec_from_file_location("market_data", PATH)
MARKET = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MARKET)


def row(stamp):
    return [stamp, "100", "101", "99", "100.5", "12", stamp + 60_000,
            "1200", 20, "6", "600", "0"]


class FuturesHistoryPaginationTests(unittest.TestCase):
    def test_paginates_backwards_and_returns_sorted_unique_closed_candles(self):
        pages = [
            [row(6), row(7), row(8), row(9)],
            [row(4), row(5)]
        ]
        with patch.object(MARKET, "request_json", side_effect=pages) as request, \
             patch.object(MARKET.time, "time", return_value=10_000_000):
            candles = MARKET.candles("5m", limit=6)
        self.assertEqual([c["time"] for c in candles], [4, 5, 6, 7, 8, 9])
        self.assertEqual(request.call_count, 2)
        self.assertEqual(request.call_args_list[1].args[1]["endTime"], 5)

    def test_rejects_nonpositive_history_limit(self):
        with self.assertRaises(ValueError):
            MARKET.candles("5m", limit=0)


if __name__ == "__main__":
    unittest.main()
