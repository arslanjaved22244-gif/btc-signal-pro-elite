import importlib.util
import unittest
from pathlib import Path

PATH = Path(__file__).resolve().parents[1] / "ai_model.py" / "ai_model.py"
SPEC = importlib.util.spec_from_file_location("btc_ai_model_rules", PATH)
AI = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(AI)


class ActionableDecisionRuleTests(unittest.TestCase):
    def test_class_distribution_reports_imbalance_and_weights(self):
        report = AI.class_distribution([0, 1, 1, 1, 2])
        self.assertEqual(report["samples"], 5)
        self.assertEqual(report["counts"], {"SHORT": 1, "WAIT": 3, "LONG": 1})
        self.assertEqual(report["percentages"]["WAIT"], 60.0)
        self.assertEqual(report["balanced_class_weights"]["SHORT"], 1.66667)
        self.assertEqual(report["balanced_class_weights"]["WAIT"], 0.55556)

    def test_adaptive_label_threshold_floor_matches_reported_metadata(self):
        candles = [
            {"open": 100.0, "high": 100.0, "low": 100.0, "close": 100.0}
            for _ in range(20)
        ]
        threshold = AI.adaptive_move_threshold(candles, 19)
        self.assertAlmostEqual(threshold * 100.0, AI.LABEL_MIN_EDGE_PCT, places=8)
        self.assertEqual(AI.LABEL_ATR_PERIOD, 14)
        self.assertEqual(AI.FUTURE_CANDLES, 3)

    def test_wait_probability_keeps_wait(self):
        self.assertEqual(AI.predict_actionable_class([0.35, 0.40, 0.25], 0.30), 1)

    def test_low_directional_confidence_is_wait(self):
        self.assertEqual(AI.predict_actionable_class([0.46, 0.20, 0.34], 0.30), 1)

    def test_small_top_two_margin_is_wait(self):
        self.assertEqual(AI.predict_actionable_class([0.47, 0.10, 0.43], 0.30), 1)

    def test_strong_short_is_actionable_candidate(self):
        self.assertEqual(AI.predict_actionable_class([0.62, 0.18, 0.20], 0.30), 0)

    def test_strong_long_is_actionable_candidate(self):
        self.assertEqual(AI.predict_actionable_class([0.18, 0.20, 0.62], 0.30), 2)


    def test_precomputed_features_include_causal_market_context(self):
        candles = []
        price = 10000.0
        for i in range(260):
            drift = 1.0 if i % 3 else -0.4
            open_price = price
            close = price + drift
            candles.append({
                "time": i * 300000, "open": open_price,
                "high": max(open_price, close) + 2.0,
                "low": min(open_price, close) - 1.5,
                "close": close, "volume": 100.0 + i % 11
            })
            price = close
        prepared = AI.precompute_candle_features(candles)
        self.assertEqual(len(prepared[199]), 23)
        self.assertEqual(len(prepared[-1]), 23)
        self.assertTrue(all(value == value for value in prepared[-1]))
        # Changing a future candle must not alter an earlier feature vector.
        original = list(prepared[220])
        altered = [dict(item) for item in candles]
        altered[240]["high"] += 500.0
        altered[240]["volume"] *= 10.0
        changed = AI.precompute_candle_features(altered)
        self.assertEqual(original, changed[220])

    def test_ensemble_prediction_uses_same_declared_weights(self):
        class Stub:
            def __init__(self, values):
                self.values = values
        model = {
            "full_history": Stub([0.8, 0.1, 0.1]),
            "recent_regime": Stub([0.1, 0.8, 0.1]),
            "centroid": Stub([0.1, 0.1, 0.8]),
            "stumps": Stub([0.4, 0.3, 0.3])
        }
        original_predict = AI.predict
        original_centroid = AI.predict_centroid
        original_stumps = AI.predict_stumps
        try:
            AI.predict = lambda model, row: model.values
            AI.predict_centroid = lambda model, row: model.values
            AI.predict_stumps = lambda model, row: model.values
            result = AI.predict_ensemble(model, [0.0])
        finally:
            AI.predict = original_predict
            AI.predict_centroid = original_centroid
            AI.predict_stumps = original_stumps
        self.assertAlmostEqual(sum(result), 1.0, places=8)
        self.assertAlmostEqual(result[0], 0.35*0.8 + 0.20*0.1 + 0.20*0.1 + 0.25*0.4)
        self.assertAlmostEqual(result[1], 0.35*0.1 + 0.20*0.8 + 0.20*0.1 + 0.25*0.3)



class ValidationGateTests(unittest.TestCase):
    def passing_validation(self):
        return {
            "accuracy": 65.0,
            "macro_f1": 35.0,
            "majority_class_baseline_pct": 59.0,
            "out_of_sample_samples": 1200,
            "cost_aware_backtest": {
                "trades": 60,
                "average_net_trade_return_pct": 0.12,
                "estimated_net_win_rate_pct": 55.0,
                "directional_performance": {
                    "LONG": {"trades": 30, "average_net_trade_return_pct": 0.15, "net_win_rate_pct": 56.0},
                    "SHORT": {"trades": 30, "average_net_trade_return_pct": 0.09, "net_win_rate_pct": 54.0},
                },
            },
        }

    def test_validation_gate_passes_only_when_every_evidence_check_passes(self):
        passed, report = AI.evaluate_validation_gate(self.passing_validation(), True)
        self.assertTrue(passed)
        self.assertTrue(all(report["checks"].values()))
        self.assertEqual(report["decision"], "directional signals allowed")

    def test_validation_gate_blocks_non_futures_training_source(self):
        passed, report = AI.evaluate_validation_gate(self.passing_validation(), False)
        self.assertFalse(passed)
        self.assertFalse(report["checks"]["futures_source_passed"])

    def test_validation_gate_blocks_each_failed_performance_requirement(self):
        mutations = {
            "accuracy_passed": lambda v: v.update(accuracy=37.9),
            "macro_f1_passed": lambda v: v.update(macro_f1=29.9),
            "majority_baseline_passed": lambda v: v.update(accuracy=59.0, majority_class_baseline_pct=59.0),
            "minimum_backtest_trades_passed": lambda v: v["cost_aware_backtest"].update(trades=29),
            "minimum_out_of_sample_samples_passed": lambda v: v.update(out_of_sample_samples=299),
            "positive_average_net_return_passed": lambda v: v["cost_aware_backtest"].update(average_net_trade_return_pct=-0.01),
            "net_win_rate_passed": lambda v: v["cost_aware_backtest"].update(estimated_net_win_rate_pct=49.9),
            "short_direction_passed": lambda v: v["cost_aware_backtest"]["directional_performance"]["SHORT"].update(average_net_trade_return_pct=-0.01),
            "long_direction_passed": lambda v: v["cost_aware_backtest"]["directional_performance"]["LONG"].update(net_win_rate_pct=49.9),
        }
        for failed_check, mutate in mutations.items():
            with self.subTest(check=failed_check):
                validation = self.passing_validation()
                mutate(validation)
                passed, report = AI.evaluate_validation_gate(validation, True)
                self.assertFalse(passed)
                self.assertFalse(report["checks"][failed_check])
                self.assertEqual(report["decision"], "WAIT only — profitability evidence insufficient")

    def test_validation_gate_rejects_missing_profit_evidence(self):
        validation = self.passing_validation()
        validation["cost_aware_backtest"]["average_net_trade_return_pct"] = None
        passed, report = AI.evaluate_validation_gate(validation, True)
        self.assertFalse(passed)
        self.assertFalse(report["checks"]["positive_average_net_return_passed"])


if __name__ == "__main__":
    unittest.main()
