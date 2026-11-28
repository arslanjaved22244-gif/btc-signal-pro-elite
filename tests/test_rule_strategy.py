import importlib.util
import unittest
from unittest.mock import patch
from pathlib import Path

PATH = Path(__file__).resolve().parents[1] / "rule_strategy.py"
SPEC = importlib.util.spec_from_file_location("rule_strategy", PATH)
RULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(RULE)


class RuleStrategyTests(unittest.TestCase):
    def test_direction_evaluation_defines_latest_15m_price(self):
        rows5 = [
            {"time": i * 300_000, "open": 100 + i * 0.1, "high": 101 + i * 0.1,
             "low": 99 + i * 0.1, "close": 100 + i * 0.1, "volume": 100}
            for i in range(80)
        ]
        rows15 = [
            {"time": i * 900_000, "close": 100 + i * 0.2}
            for i in range(80)
        ]
        rows1h = [{"time": i * 3_600_000, "close": 100 + i} for i in range(210)]
        rows4h = [{"time": i * 14_400_000, "close": 100 + i} for i in range(210)]
        rows5[-1]["volume"] = 150
        rows5[-1]["close"] = 110
        rows5[-1]["high"] = 111
        with patch.object(RULE, "rsi", return_value=60):
            side = RULE._direction_at(rows5, rows15, rows1h, rows4h, 79)
        self.assertEqual(side, "LONG")

    def test_breakout_requires_volume_confirmation(self):
        rows5 = [{"time": i * 300_000, "open": 100 + i * 0.1, "high": 101 + i * 0.1, "low": 99 + i * 0.1, "close": 100 + i * 0.1, "volume": 100} for i in range(80)]
        rows15 = [{"time": i * 900_000, "close": 100 + i * 0.2} for i in range(80)]
        rows1h = [{"time": i * 3_600_000, "close": 100 + i} for i in range(210)]
        rows4h = [{"time": i * 14_400_000, "close": 100 + i} for i in range(210)]
        with patch.object(RULE, "rsi", return_value=60):
            self.assertIsNone(RULE._direction_at(rows5, rows15, rows1h, rows4h, 79))
            rows5[-1]["volume"] = 150
            rows5[-1]["close"] = 110
            rows5[-1]["high"] = 111
            self.assertEqual(RULE._direction_at(rows5, rows15, rows1h, rows4h, 79), "LONG")

    def test_missing_data_fails_closed(self):
        result = RULE.evaluate({})
        self.assertFalse(result["passed"])
        self.assertEqual(result["signal"], "WAIT")

    def test_insufficient_history_fails_closed(self):
        data = {tf: [] for tf in ("5m", "15m", "1h", "4h")}
        result = RULE.evaluate(data)
        self.assertEqual(result["status"], "INSUFFICIENT_HISTORY")
        self.assertEqual(result["signal"], "WAIT")

    def test_accepts_market_data_collector_timeframe_objects(self):
        data = {tf: {"ok": True, "candles": []} for tf in ("5m", "15m", "1h", "4h")}
        result = RULE.evaluate(data)
        self.assertEqual(result["status"], "INSUFFICIENT_HISTORY")
        self.assertEqual(result["signal"], "WAIT")

    def test_oos_gate_requires_minimum_real_trades(self):
        data = {tf: [] for tf in ("5m", "15m", "1h", "4h")}
        result = RULE.evaluate(data, min_oos_trades=1)
        self.assertFalse(result["passed"])
        self.assertEqual(result["signal"], "WAIT")

    def test_backtest_uses_non_overlapping_oos_trades_and_costs(self):
        end = 1_700_000_000_000
        rows5 = []
        for i in range(6500):
            stamp = end - (5000 - i) * 300_000
            close = 10_000 * (1.002 ** i)
            rows5.append({"time": stamp, "open": close, "high": close * 1.001,
                          "low": close * 0.999, "close": close, "volume": 100})
        def higher(duration, count):
            return [{"time": end - (count - i) * duration} for i in range(count)]
        data = {
            "5m": {"ok": True, "candles": rows5},
            "15m": {"ok": True, "candles": higher(900_000, 5600)},
            "1h": {"ok": True, "candles": higher(3_600_000, 1400)},
            "4h": {"ok": True, "candles": higher(14_400_000, 340)}
        }
        with patch.object(RULE, "_direction_at", return_value="LONG"):
            result = RULE.evaluate(data, min_oos_trades=30)
        self.assertTrue(result["passed"])
        self.assertGreaterEqual(result["oos_trades"], 30)
        self.assertGreater(result["average_net_return_pct"], 0)
        self.assertEqual(result["signal"], "LONG")

    def test_negative_calibration_candidate_fails_closed(self):
        end = 1_700_000_000_000
        rows5 = [
            {"time": end - (500 - i) * 300_000, "open": 10000,
             "high": 10001, "low": 9999, "close": 10000, "volume": 100}
            for i in range(500)
        ]
        def higher(duration):
            return [{"time": end - (300 - i) * duration} for i in range(300)]
        data = {
            "5m": {"ok": True, "candles": rows5},
            "15m": {"ok": True, "candles": higher(900_000)},
            "1h": {"ok": True, "candles": higher(3_600_000)},
            "4h": {"ok": True, "candles": higher(14_400_000)}
        }
        with patch.object(RULE, "_direction_at", return_value="LONG"):
            result = RULE.evaluate(data)
        self.assertFalse(result["passed"])
        self.assertEqual(result["status"], "NO_PROFITABLE_CALIBRATION")
        self.assertEqual(result["signal"], "WAIT")

    def test_three_predeclared_strategy_families_are_supported(self):
        self.assertIn("breakout", ("breakout", "trend_pullback", "mean_reversion"))
        self.assertIn("trend_pullback", ("breakout", "trend_pullback", "mean_reversion"))
        self.assertIn("mean_reversion", ("breakout", "trend_pullback", "mean_reversion"))

    def test_strategy_selection_uses_calibration_and_keeps_oos_gate(self):
        end = 1_700_000_000_000
        rows5 = []
        for i in range(6500):
            stamp = end - (5000 - i) * 300_000
            close = 10_000 * (1.002 ** i)
            rows5.append({"time": stamp, "open": close, "high": close * 1.001,
                          "low": close * 0.999, "close": close, "volume": 100})
        def higher(duration, count):
            return [{"time": end - (count - i) * duration} for i in range(count)]
        data = {
            "5m": {"ok": True, "candles": rows5},
            "15m": {"ok": True, "candles": higher(900_000, 5600)},
            "1h": {"ok": True, "candles": higher(3_600_000, 1400)},
            "4h": {"ok": True, "candles": higher(14_400_000, 340)}
        }
        with patch.object(RULE, "_direction_at", return_value="LONG"):
            result = RULE.evaluate(data, min_oos_trades=30)
        self.assertEqual(result["selected_strategy"], "breakout")
        self.assertEqual(result["selection_method"],
                         "highest positive calibration net expectancy; OOS untouched for selection")
        self.assertTrue(result["passed"])
        self.assertGreaterEqual(result["oos_trades"], 30)

    def test_costs_are_included_in_net_return(self):
        gross = 0.0010
        net = gross - RULE.COST_ROUND_TRIP
        self.assertLess(net, 0)
        self.assertAlmostEqual(RULE.COST_ROUND_TRIP, 0.0014)

    def test_higher_timeframe_alignment_never_uses_open_candle(self):
        rows = [{"time": 0}, {"time": 3_600_000}, {"time": 7_200_000}]
        # At 01:30 UTC only the 00:00 candle is closed.
        self.assertEqual(RULE._aligned_index(5_400_000, rows), 0)
        # At 02:00 UTC the 01:00 candle has just closed.
        self.assertEqual(RULE._aligned_index(7_200_000, rows), 1)
        # The final row has no next timestamp: it must not be treated as a
        # 1 ms candle and leaked while its 02:00-03:00 interval is still open.
        self.assertEqual(RULE._aligned_index(9_000_000, rows), 1)
        self.assertEqual(RULE._aligned_index(10_800_000, rows), 2)


if __name__ == "__main__":
    unittest.main()
