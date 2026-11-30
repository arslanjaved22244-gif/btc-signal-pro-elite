import importlib.util
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("btc_market_data_15m", ROOT / "market_data.py")
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


class FiveCoin15mPipelineTests(unittest.TestCase):
    def candle(self, stamp, index):
        return {
            "time": stamp, "open": 100 + index, "high": 102 + index,
            "low": 99 + index, "close": 101 + index, "volume": 2.0,
            "quote_volume": 200.0, "trades": 10,
            "taker_buy_base": 1.0, "taker_buy_quote": 100.0
        }

    def test_strategy_timeframes_exclude_5m_and_1h(self):
        self.assertEqual(MODULE.TIMEFRAMES, ("15m", "4h", "1d"))
        self.assertEqual(MODULE.SYMBOL, "BTCUSDT")

    def test_four_hour_aggregation_requires_16_complete_utc_aligned_15m_candles(self):
        start = 1_704_067_200_000  # UTC midnight, divisible by four hours
        rows = [self.candle(start + i * 900_000, i) for i in range(16)]
        result = MODULE._aggregate_utc_15m(rows, 16, "4h")
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["source_candles"], 16)
        self.assertEqual(result[0]["open"], rows[0]["open"])
        self.assertEqual(result[0]["close"], rows[-1]["close"])
        self.assertEqual(result[0]["high"], max(x["high"] for x in rows))
        self.assertEqual(result[0]["low"], min(x["low"] for x in rows))

    def test_daily_aggregation_requires_96_complete_utc_aligned_15m_candles(self):
        start = 1_704_067_200_000
        rows = [self.candle(start + i * 900_000, i) for i in range(96)]
        result = MODULE._aggregate_utc_15m(rows, 96, "1d")
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["source_candles"], 96)
        self.assertEqual(result[0]["timeframe"], "1d")

    def test_partial_aggregation_group_is_discarded(self):
        start = 1_704_067_200_000
        rows = [self.candle(start + i * 900_000, i) for i in range(15)]
        self.assertEqual(MODULE._aggregate_utc_15m(rows, 16, "4h"), [])

    def test_gap_in_native_15m_data_discards_aggregate(self):
        start = 1_704_067_200_000
        rows = [self.candle(start + i * 900_000, i) for i in range(16)]
        rows[7]["time"] += 900_000
        self.assertEqual(MODULE._aggregate_utc_15m(rows, 16, "4h"), [])


if __name__ == "__main__":
    unittest.main()
