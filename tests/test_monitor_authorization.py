import importlib.util
import unittest
from datetime import datetime, timezone, timedelta
from pathlib import Path

PATH = Path(__file__).resolve().parents[1] / "bot" / "monitor.py"
SPEC = importlib.util.spec_from_file_location("btc_monitor", PATH)
MONITOR = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MONITOR)


class MonitorAuthorizationTests(unittest.TestCase):
    def setUp(self):
        self.current = datetime(2026, 11, 29, 12, 0, tzinfo=timezone.utc)
        self.payload = {
            "generated_at": (self.current - timedelta(minutes=1)).isoformat(),
            "execution": "MANUAL_ONLY_NO_ORDERS",
            "signal": "LONG",
            "ml_context": {
                "validation_passed": True,
                "futures_source": True,
                "market_alignment": {"passed": True},
            },
            "data_quality": {"status": "HEALTHY"},
            "institutional_quality_gate": {"passed": True},
            "independent_rule_strategy": {"passed": True},
            "news_guard": {"available": True, "block": False},
        }

    def test_all_independent_gates_allow_main_direction(self):
        self.assertEqual(MONITOR.validated_main_direction(self.payload, self.current), "LONG")

    def test_missing_or_failed_quality_gate_forces_wait(self):
        self.payload["institutional_quality_gate"]["passed"] = False
        self.assertEqual(MONITOR.validated_main_direction(self.payload, self.current), "WAIT")

    def test_unvalidated_ml_or_rule_strategy_forces_wait(self):
        self.payload["ml_context"]["validation_passed"] = False
        self.assertEqual(MONITOR.validated_main_direction(self.payload, self.current), "WAIT")
        self.payload["ml_context"]["validation_passed"] = True
        self.payload["independent_rule_strategy"]["passed"] = False
        self.assertEqual(MONITOR.validated_main_direction(self.payload, self.current), "WAIT")

    def test_stale_main_signal_forces_wait(self):
        self.payload["generated_at"] = (self.current - timedelta(minutes=21)).isoformat()
        self.assertEqual(MONITOR.validated_main_direction(self.payload, self.current), "WAIT")

    def test_missing_news_monitor_forces_wait(self):
        self.payload["news_guard"]["available"] = False
        self.assertEqual(MONITOR.validated_main_direction(self.payload, self.current), "WAIT")

    def test_derivatives_flow_cannot_create_direction_without_main_authorization(self):
        market = {
            "funding_rate": 0.0, "oi_change_5m_pct": 0.0,
            "orderbook_imbalance": 0.5, "cvd_proxy": 0.5,
            "taker_buy_ratio": 0.8, "volatility_status": "NORMAL",
            "atr_5m_pct": 0.1, "latest_range_atr_ratio": 1.0,
        }
        signal, _ = MONITOR.score_signal(market, False, "WAIT")
        self.assertEqual(signal, "WAIT")


if __name__ == "__main__":
    unittest.main()
