import importlib.util
import unittest
from pathlib import Path

MODULE_PATH = Path(__file__).resolve().parents[1] / "walk_forward_optimizer.py"
SPEC = importlib.util.spec_from_file_location("walk_forward_optimizer", MODULE_PATH)
OPT = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(OPT)


def candles(count=900):
    rows = []
    price = 30000.0
    for i in range(count):
        # Deterministic, alternating trend data; used only to test mechanics.
        drift = 8.0 if (i // 120) % 2 == 0 else -6.0
        open_price = price
        price += drift
        rows.append({
            "time": 1700000000000 + i * 300000,
            "open": open_price,
            "high": max(open_price, price) + 15,
            "low": min(open_price, price) - 15,
            "close": price,
            "volume": 100.0
        })
    return rows


class WalkForwardOptimizerTests(unittest.TestCase):
    def test_rejects_too_few_candles(self):
        with self.assertRaises(ValueError):
            OPT.validate_candles(candles(499))

    def test_rejects_non_chronological_timestamps(self):
        rows = candles(300)
        rows[20]["time"] = rows[19]["time"]
        with self.assertRaises(ValueError):
            OPT.validate_candles(rows)

    def test_rejects_invalid_ohlc(self):
        rows = candles(300)
        rows[10]["high"] = rows[10]["low"] - 1
        with self.assertRaises(ValueError):
            OPT.validate_candles(rows)

    def test_report_is_research_only_and_has_three_folds(self):
        report = OPT.walk_forward(candles())
        self.assertEqual(report["authorization"], "RESEARCH_ONLY_NOT_A_LIVE_SIGNAL")
        self.assertEqual(len(report["folds"]), 3)
        self.assertIn(report["status"], ("PASS_RESEARCH_GATE", "FAIL_RESEARCH_GATE"))

    def test_costs_cannot_be_negative(self):
        with self.assertRaises(ValueError):
            OPT.walk_forward(candles(), fee_bps=-1)


if __name__ == "__main__":
    unittest.main()
