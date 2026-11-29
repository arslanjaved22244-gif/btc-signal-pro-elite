import importlib.util
import unittest
from pathlib import Path

MODULE_PATH = Path(__file__).resolve().parents[1] / "walk_forward_optimizer.py"
SPEC = importlib.util.spec_from_file_location("walk_forward_optimizer", MODULE_PATH)
OPT = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(OPT)


def candles(count=900):
    rows, price = [], 30000.0
    for i in range(count):
        drift = 8.0 if (i // 120) % 2 == 0 else -6.0
        open_price = price
        price += drift
        rows.append({"time": 1700000000000 + i * 300000, "open": open_price,
                     "high": max(open_price, price) + 15, "low": min(open_price, price) - 15,
                     "close": price, "volume": 100.0})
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

    def test_atr_series_warmup_and_values(self):
        rows = candles(30)
        values = OPT.atr_series(rows, 14)
        self.assertIsNone(values[12])
        self.assertIsNotNone(values[13])
        self.assertGreater(values[13], 0)

    def test_range_setup_requires_sweep_and_volume(self):
        rows = candles(60)
        closes = [x["close"] for x in rows]
        fast, slow = OPT.ema(closes, 8), OPT.ema(closes, 40)
        momentum = [30.0] * len(rows)
        atrs = OPT.atr_series(rows)
        rows[-1]["low"] = min(x["low"] for x in rows[-21:-1]) - 50
        rows[-1]["close"] = min(x["low"] for x in rows[-21:-1]) + 10
        rows[-1]["volume"] = 200
        side, regime, reason = OPT.entry_setup(rows, 59, fast, slow, momentum, atrs,
                                               {"slow": 40, "trend_atr_spread": 100,
                                                "volume_multiple": 1.2, "range_rsi_low": 35,
                                                "range_rsi_high": 65, "trend_rsi_long": 68,
                                                "trend_rsi_short": 32})
        self.assertEqual(side, 1)
        self.assertEqual(regime, "RANGE")
        self.assertIn("sweep", reason)

    def test_report_is_research_only_and_has_three_folds(self):
        report = OPT.walk_forward(candles())
        self.assertEqual(report["authorization"], "RESEARCH_ONLY_NOT_A_LIVE_SIGNAL")
        self.assertEqual(len(report["folds"]), 3)
        self.assertIn(report["status"], ("PASS_RESEARCH_GATE", "FAIL_RESEARCH_GATE"))
        for fold in report["folds"]:
            if fold["status"] == "NO_QUALIFIED_TRAINING_EDGE":
                self.assertGreater(fold["training_candidates_tested"], 0)
                self.assertIn("rejection_counts_not_mutually_exclusive", fold)
                self.assertLessEqual(len(fold["best_rejected_candidates_diagnostic_only"]), 5)


    def test_simulator_counts_unrealized_drawdown_before_exit(self):
        rows = candles(90)
        params = {"fast": 8, "slow": 40, "rsi_period": 14, "atr_period": 14,
                  "trend_atr_spread": 0.0, "trend_rsi_long": 100, "trend_rsi_short": 0,
                  "range_rsi_low": 0, "range_rsi_high": 100, "volume_multiple": 0.0,
                  "stop_atr": 100.0, "reward_risk": 10.0, "max_hold_bars": 80}
        # Force a large adverse close after the strategy has entered; the loss
        # should appear in drawdown even before the eventual time-based exit.
        rows[60]["close"] = rows[60]["open"] * 0.90
        rows[60]["low"] = rows[60]["close"] - 1
        result = OPT.simulate(rows, params, fee_bps=0, slippage_bps=0, score_start=50)
        self.assertGreater(result["max_drawdown_pct"], 0.0)

    def test_simulator_reports_long_short_attribution_without_changing_gate(self):
        rows = candles(120)
        params = {"fast": 8, "slow": 40, "rsi_period": 14, "atr_period": 14,
                  "trend_atr_spread": 0.0, "trend_rsi_long": 100, "trend_rsi_short": 0,
                  "range_rsi_low": 0, "range_rsi_high": 100, "volume_multiple": 0.0,
                  "stop_atr": 100.0, "reward_risk": 10.0, "max_hold_bars": 8}
        result = OPT.simulate(rows, params, fee_bps=5, slippage_bps=2, score_start=50)
        attribution = result["directional_attribution"]
        self.assertEqual(set(attribution), {"LONG", "SHORT"})
        self.assertIn("strategy_family_attribution", result)
        self.assertIn("setup_regime_attribution", result)
        self.assertIn("unspecified", result["strategy_family_attribution"])
        self.assertEqual(
            sum(x["trades"] for x in result["strategy_family_attribution"].values()),
            result["trades"]
        )
        for side in attribution.values():
            self.assertIn("trades", side)
            self.assertIn("profit_factor", side)
            self.assertIn("net_return_pct_compounded", side)

    def test_squeeze_release_requires_compression_expansion_and_breakout(self):
        rows = []
        price = 1000.0
        for i in range(105):
            width = 10.0 if i < 80 else 1.0
            rows.append({"time": 1700000000000 + i * 300000,
                         "open": price, "high": price + width,
                         "low": price - width, "close": price,
                         "volume": 100.0})
        rows.append({"time": 1700000000000 + 105 * 300000,
                     "open": price, "high": price + 30,
                     "low": price - 1, "close": price + 25,
                     "volume": 200.0})
        atrs = OPT.atr_series(rows, 14)
        side, reason = OPT.squeeze_release_signal(rows, 105, atrs, 1.0)
        self.assertEqual(side, 1)
        self.assertIn("squeeze release", reason)

    def test_parameter_grid_includes_directional_variants(self):
        grid = list(OPT.parameter_grid())
        modes = {p["direction_mode"] for p in grid}
        self.assertEqual(modes, {"both", "long_only", "short_only"})
        self.assertEqual(len(grid), 864)

    def test_direction_filter_blocks_opposite_side(self):
        rows = candles(120)
        params = {"fast": 8, "slow": 40, "rsi_period": 14, "atr_period": 14,
                  "trend_atr_spread": 0.0, "trend_rsi_long": 100, "trend_rsi_short": 0,
                  "range_rsi_low": 0, "range_rsi_high": 100, "volume_multiple": 0.0,
                  "stop_atr": 100.0, "reward_risk": 10.0, "max_hold_bars": 8,
                  "direction_mode": "long_only"}
        result = OPT.simulate(rows, params, fee_bps=0, slippage_bps=0, score_start=50)
        self.assertEqual(result["directional_attribution"]["SHORT"]["trades"], 0)

    def test_costs_cannot_be_negative(self):
        with self.assertRaises(ValueError):
            OPT.walk_forward(candles(), fee_bps=-1)


if __name__ == "__main__":
    unittest.main()
