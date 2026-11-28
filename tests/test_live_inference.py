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

    def test_wait_only_threshold_blocks_directional_candidate(self):
        self.assertEqual(AI.predict_actionable_class([0.8, 0.1, 0.1], 1.0), 1)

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


if __name__ == "__main__":
    unittest.main()
