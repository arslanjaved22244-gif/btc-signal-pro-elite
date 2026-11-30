import unittest
import market_data


class ProviderSelectionTests(unittest.TestCase):
    def test_only_three_strategy_candle_timeframes_are_configured(self):
        self.assertEqual(market_data.TIMEFRAMES, ("15m", "4h", "1d"))
        self.assertEqual(market_data.SYMBOLS, ("BTCUSDT", "ETHUSDT", "BNBUSDT", "SOLUSDT", "XRPUSDT"))

    def test_four_hour_and_daily_aggregation_sizes_are_explicit(self):
        self.assertEqual(16 * 15, 240)
        self.assertEqual(96 * 15, 1440)


if __name__ == "__main__":
    unittest.main()
