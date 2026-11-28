import importlib.util
import unittest
from pathlib import Path

PATH = Path(__file__).resolve().parents[1] / "rule_strategy.py"
SPEC = importlib.util.spec_from_file_location("rule_strategy", PATH)
RULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(RULE)


class RuleStrategyTests(unittest.TestCase):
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


if __name__ == "__main__":
    unittest.main()
