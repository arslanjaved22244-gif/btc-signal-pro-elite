import importlib.util
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("btc_live_inference", ROOT / "live_inference.py")
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)

AI_SPEC = importlib.util.spec_from_file_location("btc_ai_threshold_tests", ROOT / "ai_model.py" / "ai_model.py")
AI = importlib.util.module_from_spec(AI_SPEC)
AI_SPEC.loader.exec_module(AI)


class LiveInferenceSafetyTests(unittest.TestCase):
    def test_fresh_candidate_stays_wait_when_historical_validation_fails(self):
        self.assertEqual(MODULE.authorize_candidate("LONG", {"passed": False}), "WAIT")

    def test_validated_directional_candidate_can_pass_authorization(self):
        self.assertEqual(MODULE.authorize_candidate("SHORT", {"passed": True}), "SHORT")

    def test_unknown_candidate_is_never_authorized(self):
        self.assertEqual(MODULE.authorize_candidate("BUY_NOW", {"passed": True}), "WAIT")

    def test_feature_schema_mismatch_blocks_old_model_bundle(self):
        with self.assertRaisesRegex(RuntimeError, "feature schema mismatch"):
            MODULE.validate_feature_schema(
                {"feature_version": "causal-context-v2"},
                AI.FEATURE_VERSION
            )

    def test_matching_feature_schema_is_accepted(self):
        self.assertTrue(MODULE.validate_feature_schema(
            {"feature_version": AI.FEATURE_VERSION},
            AI.FEATURE_VERSION
        ))

    def test_wait_only_threshold_blocks_directional_candidate(self):
        self.assertEqual(AI.predict_actionable_class([0.8, 0.1, 0.1], 1.0), 1)

    def test_wait_only_block_reason_identifies_failed_cost_aware_calibration(self):
        self.assertEqual(
            AI.actionable_block_reason([0.80, 0.10, 0.10], 1.0),
            "no_qualifying_cost_aware_calibration"
        )

    def test_directional_block_reason_reports_confidence_and_margin_separately(self):
        self.assertEqual(AI.actionable_block_reason([0.45, 0.40, 0.15], 0.50), "direction_confidence")
        self.assertEqual(AI.actionable_block_reason([0.50, 0.45, 0.05], 0.60), "confidence_margin")

    def test_net_cost_is_subtracted_from_threshold_evaluation(self):
        probs = [[0.05, 0.05, 0.90] for _ in range(30)]
        returns = [0.002 for _ in range(30)]
        result = AI.cost_aware_threshold_score(probs, returns, 0, 0.20, 0.14, 5)
        self.assertIsNotNone(result)
        self.assertAlmostEqual(result["average_net_return_pct"], 0.06, places=6)

    def test_threshold_evaluation_rejects_insufficient_trade_sample(self):
        probs = [[0.05, 0.05, 0.90] for _ in range(10)]
        returns = [0.01 for _ in range(10)]
        result = AI.cost_aware_threshold_score(probs, returns, 0, 0.20, 0.14, 20)
        self.assertIsNone(result)

    def test_calibration_report_keeps_wait_when_all_net_returns_are_negative(self):
        rows = [[0.0] for _ in range(300)]
        labels = [1 for _ in rows]
        returns = [0.01 for _ in rows]
        original_train = AI.train_ensemble
        original_predict = AI.predict_ensemble
        try:
            AI.train_ensemble = lambda train_rows, train_labels: {}
            AI.predict_ensemble = lambda model, row: [0.90, 0.05, 0.05]
            report = AI.wait_threshold_calibration_report(
                rows, labels, returns, round_trip_cost_pct=0.14,
                minimum_calibration_trades=1
            )
        finally:
            AI.train_ensemble = original_train
            AI.predict_ensemble = original_predict
        self.assertEqual(report["selected_threshold"], 1.0)
        self.assertEqual(report["status"], "WAIT_ONLY_NO_QUALIFYING_EDGE")
        self.assertTrue(all(not item["eligible"] for item in report["candidates"]))

    def test_calibration_report_exposes_candidates_and_cost_assumption(self):
        rows = [[0.0] for _ in range(300)]
        labels = [1 for _ in rows]
        returns = [-0.01 for _ in rows]
        original_train = AI.train_ensemble
        original_predict = AI.predict_ensemble
        try:
            AI.train_ensemble = lambda train_rows, train_labels: {}
            AI.predict_ensemble = lambda model, row: [0.90, 0.05, 0.05]
            report = AI.wait_threshold_calibration_report(
                rows, labels, returns, round_trip_cost_pct=0.14,
                minimum_calibration_trades=1
            )
        finally:
            AI.train_ensemble = original_train
            AI.predict_ensemble = original_predict
        self.assertEqual(report["selected_threshold"], 0.2)
        self.assertEqual(report["status"], "COST_AWARE_THRESHOLD_SELECTED")
        self.assertEqual(len(report["candidates"]), 11)
        self.assertTrue(all("trades" in item and "eligible" in item for item in report["candidates"]))


if __name__ == "__main__":
    unittest.main()
