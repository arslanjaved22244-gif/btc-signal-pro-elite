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

    def test_oos_gate_requires_minimum_real_trades(self):
        # The strategy must not authorize a signal just because a direction exists.
        data = {tf: [] for tf in ("5m", "15m", "1h", "4h")}
        result = RULE.evaluate(data, min_oos_trades=1)
        self.assertFalse(result["passed"])
        self.assertEqual(result["signal"], "WAIT")

    def test_costs_are_not_ignored(self):
        self.assertAlmostEqual(RULE.COST_ROUND_TRIP, 0.0014)


if __name__ == "__main__":
    unittest.main()
