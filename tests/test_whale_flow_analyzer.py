import unittest

from whale_flow_analyzer import build_report, classify_flow


class WhaleFlowAnalyzerTests(unittest.TestCase):
    def test_buy_pressure(self):
        self.assertEqual(classify_flow({"status": "OBSERVED_LARGE_TRADE_PROXY",
                                        "large_buy_notional_usdt": 150,
                                        "large_sell_notional_usdt": 50})[0],
                         "LARGE_BUY_PRESSURE")

    def test_sell_pressure(self):
        self.assertEqual(classify_flow({"status": "OBSERVED_LARGE_TRADE_PROXY",
                                        "large_buy_notional_usdt": 40,
                                        "large_sell_notional_usdt": 160})[0],
                         "LARGE_SELL_PRESSURE")

    def test_zero_flow_is_not_sell(self):
        self.assertEqual(classify_flow({"status": "OBSERVED_LARGE_TRADE_PROXY",
                                        "large_buy_notional_usdt": 0,
                                        "large_sell_notional_usdt": 0})[0],
                         "NO_LARGE_TRADE_OBSERVED")

    def test_missing_data_is_unavailable(self):
        self.assertEqual(classify_flow({"status": "UNAVAILABLE"})[0],
                         "DATA_UNAVAILABLE")

    def test_report_ranks_buy_pressure_first(self):
        payload = {"markets": {"SPOT": {"results": [
            {"symbol": "AAAUSDT", "direction": "WAIT", "large_trade_flow": {
                "status": "OBSERVED_LARGE_TRADE_PROXY",
                "large_buy_notional_usdt": 100, "large_sell_notional_usdt": 0}},
            {"symbol": "BBBUSDT", "direction": "WAIT", "large_trade_flow": {
                "status": "OBSERVED_LARGE_TRADE_PROXY",
                "large_buy_notional_usdt": 0, "large_sell_notional_usdt": 100}}
        ]}}}
        report = build_report(payload)
        self.assertEqual(report["ranked_pairs"][0]["symbol"], "AAAUSDT")
        self.assertEqual(report["summary"]["pairs_ranked"], 2)


if __name__ == "__main__":
    unittest.main()
