import importlib.util
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("btc_market_data", ROOT / "market_data.py")
MARKET = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MARKET)


class FiveCoinHistoryTests(unittest.TestCase):
    def test_only_native_15m_candle_interval_is_supported(self):
        self.assertEqual(MARKET.TIMEFRAMES, ("15m", "4h", "1d"))

    def test_utc_4h_aggregation_uses_sixteen_15m_bars(self):
        start = 1704067200000
        rows = [{
            "time": start + i * 900000, "open": 100+i, "high": 103+i,
            "low": 99+i, "close": 102+i, "volume": 1.0,
            "quote_volume": 100.0, "trades": 5,
            "taker_buy_base": 0.5, "taker_buy_quote": 50.0
        } for i in range(16)]
        aggregated = MARKET._aggregate_utc_15m(rows, 16, "4h")
        self.assertEqual(len(aggregated), 1)
        self.assertEqual(aggregated[0]["source_candles"], 16)
        self.assertEqual(aggregated[0]["time"], start)

    def test_utc_daily_aggregation_uses_ninety_six_15m_bars(self):
        start = 1704067200000
        rows = [{
            "time": start + i * 900000, "open": 100+i, "high": 103+i,
            "low": 99+i, "close": 102+i, "volume": 1.0,
            "quote_volume": 100.0, "trades": 5,
            "taker_buy_base": 0.5, "taker_buy_quote": 50.0
        } for i in range(96)]
        aggregated = MARKET._aggregate_utc_15m(rows, 96, "1d")
        self.assertEqual(len(aggregated), 1)
        self.assertEqual(aggregated[0]["source_candles"], 96)
        self.assertEqual(aggregated[0]["time"], start)


if __name__ == "__main__":
    unittest.main()
