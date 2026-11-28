import importlib.util
import unittest
from pathlib import Path

PATH = Path(__file__).resolve().parents[1] / "live_inference.py"
SPEC = importlib.util.spec_from_file_location("btc_live_inference", PATH)
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


class LiveInferenceSafetyTests(unittest.TestCase):
    def test_fresh_candidate_stays_wait_when_historical_validation_fails(self):
        self.assertEqual(MODULE.authorize_candidate("LONG", {"passed": False}), "WAIT")

    def test_validated_directional_candidate_can_pass_authorization(self):
        self.assertEqual(MODULE.authorize_candidate("SHORT", {"passed": True}), "SHORT")

    def test_unknown_candidate_is_never_authorized(self):
        self.assertEqual(MODULE.authorize_candidate("BUY_NOW", {"passed": True}), "WAIT")


if __name__ == "__main__":
    unittest.main()
