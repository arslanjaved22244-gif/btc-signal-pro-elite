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
        newest_page = [row(stamp) for stamp in range(10_000, 11_500)]
        older_page = [row(9_998), row(9_999)]
        pages = [newest_page, older_page]
        with patch.object(MARKET, "request_json", side_effect=pages) as request, \
             patch.object(MARKET.time, "time", return_value=10_000_000):
            candles = MARKET.candles("5m", limit=1502)
        self.assertEqual(len(candles), 1502)
        self.assertEqual([c["time"] for c in candles[:2]], [9_998, 9_999])
        self.assertEqual([c["time"] for c in candles[-2:]], [11_498, 11_499])
        self.assertEqual(request.call_count, 2)
        self.assertEqual(request.call_args_list[1].args[1]["endTime"], 9_999)

    def test_rejects_nonpositive_history_limit(self):
        with self.assertRaises(ValueError):
            MARKET.candles("5m", limit=0)

    def test_strategy_timeframes_use_common_historical_window(self):
        self.assertEqual(MARKET.history_limit("5m"), 51840)
        self.assertEqual(MARKET.history_limit("15m"), 17280)
        self.assertEqual(MARKET.history_limit("1h"), 4320)
        self.assertEqual(MARKET.history_limit("4h"), 1080)
        self.assertEqual(MARKET.history_limit("1d"), 180)

    def test_unknown_timeframe_is_rejected(self):
        with self.assertRaises(ValueError):
            MARKET.history_limit("2m")


if __name__ == "__main__":
    unittest.main()
