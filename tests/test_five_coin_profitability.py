import importlib.util
import unittest
from pathlib import Path

P = Path(__file__).resolve().parents[1] / "five_coin_profitability.py"
S = importlib.util.spec_from_file_location("five_coin_profitability", P)
M = importlib.util.module_from_spec(S)
S.loader.exec_module(M)


def candles(n=900):
    rows, price = [], 30000.0
    for i in range(n):
        drift = 8.0 if (i // 100) % 2 == 0 else -7.0
        op = price
        price += drift
        rows.append({
            "time": 1699999200000 + i * 900000,
            "open": op, "high": max(op, price) + 12,
            "low": min(op, price) - 12, "close": price,
            "volume": 100 + i % 7,
            "quote_volume": (100 + i % 7) * price,
            "taker_buy_quote": (100 + i % 7) * price * (0.55 if drift > 0 else 0.45)
        })
    return rows


class FiveCoinProfitabilityTests(unittest.TestCase):
    def market(self):
        return {
            "data_quality": {"status": "DEGRADED", "history_coverage_ok": True},
            "symbols": {
                symbol: {
                    "market_type": "BINANCE_USDM_FUTURES",
                    "candle_source": "BINANCE_VISION_OFFICIAL_USDM_ARCHIVE",
                    "timeframes": {
                        "15m": {"ok": True, "candles": candles()},
                        "5m": {"ok": True, "candles": []}
                    }
                } for symbol in M.SYMBOLS
            }
        }

    def test_uses_only_five_symbols_native_15m_history(self):
        report = M.build_report(self.market())
        self.assertTrue(report["all_five_symbols_present"])
        self.assertEqual(set(report["symbol_reports"]), set(M.SYMBOLS))
        self.assertTrue(all(x["data_timeframe"] == "15m" for x in report["symbol_reports"].values()))
        self.assertTrue(all(x["cost_assumptions"]["bar_minutes"] == 15 for x in report["symbol_reports"].values()))
        self.assertEqual(report["authorization"], "RESEARCH_ONLY_NOT_A_LIVE_SIGNAL")

    def test_incomplete_coin_coverage_cannot_pass(self):
        market = self.market()
        del market["symbols"]["XRPUSDT"]
        report = M.build_report(market)
        self.assertEqual(report["status"], "INCOMPLETE_DATA")
        self.assertFalse(report["all_five_symbols_present"])
        self.assertIn("XRPUSDT", report["errors"])


if __name__ == "__main__":
    unittest.main()
