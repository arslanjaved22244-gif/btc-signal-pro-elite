import importlib.util
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

ENGINE_PATH = Path(__file__).resolve().parents[1] / "signal_engine.py"
SPEC = importlib.util.spec_from_file_location("btc_signal_engine", ENGINE_PATH)
ENGINE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(ENGINE)


def make_market():
    now_ms = int(time.time() * 1000)
    durations = {"15m": 900000, "4h": 14400000, "1d": 86400000}
    timeframes = {}
    for tf, duration in durations.items():
        rows = []
        for i in range(220):
            close = 10000.0 + i * 0.1
            rows.append({
                "time": now_ms - (220 - i) * duration - duration,
                "open": close - 0.05, "high": close + 0.5,
                "low": close - 0.5, "close": close, "volume": 100.0
            })
        timeframes[tf] = {"ok": True, "candles": rows, "age_seconds": 60}
    return {
        "market_type": "BINANCE_USDM_FUTURES", "exchange": "Binance",
        "symbol": "BTCUSDT", "timeframes": timeframes, "feeds": {}, "derived": {},
        "data_quality": {
            "status": "HEALTHY", "core_timeframes_ok": True,
            "futures_only": True, "warnings": []
        }
    }


def model_for(market, source="Binance USD-M Futures 15m"):
    last = market["timeframes"]["15m"]["candles"][-1]
    return {
        "data_source": source,
        "data_source_by_timeframe": {"15m": source, "4h": source, "1d": source},
        "last_price": last["close"], "last_candle_time": last["time"],
        "symbol": "BTC/USDT",
        "class_scores": {"LONG": 0.95, "SHORT": 0.02, "WAIT": 0.03},
        "validation_gate": {"passed": True}, "base_interval": "15m",
        "feature_timeframes": ["15m", "4h", "1d"], "model_version": "test"
    }


class FuturesSourceSafetyTests(unittest.TestCase):
    def run_engine(self, model, market=None, news=None, intelligence=None):
        market = market or make_market()
        payloads = {
            ENGINE.MARKET_FILE: market,
            ENGINE.MODEL_FILE: model,
            ENGINE.NEWS_FILE: news or {
                "available": True, "block": False,
                "generated_at": datetime.now(timezone.utc).isoformat()
            },
            ENGINE.INTELLIGENCE_FILE: intelligence or {
                "signal_quality_gate": {"passed": True, "status": "PASSED"}
            },
            ENGINE.WALK_FORWARD_FILE: {},
            ENGINE.LIQUIDATION_CLUSTER_FILE: {}
        }
        with patch.object(ENGINE, "load", side_effect=lambda p: payloads.get(p, {})):
            return ENGINE.run()

    def test_engine_strategy_timeframes_are_only_15m_4h_1d(self):
        self.assertEqual(ENGINE.TIMEFRAMES, ("15m", "4h", "1d"))
        result = self.run_engine(model_for(make_market()))
        self.assertEqual(set(result["timeframe_analysis"]), {"15m", "4h", "1d"})
        self.assertIn("atr_15m_pct", result["volatility_guard"])
        self.assertNotIn("atr_5m_pct", result["volatility_guard"])

    def test_legacy_5m_model_is_not_used_as_confirmation_but_technical_signal_remains_available(self):
        market = make_market()
        model = model_for(market)
        model["data_source_by_timeframe"] = {"5m": "Binance Futures 5m"}
        result = self.run_engine(model, market)
        self.assertEqual(result["signal"], "LONG")
        self.assertFalse(result["ml_context"]["futures_source"])
        self.assertTrue(any("ML confirmation unavailable" in x for x in result["warnings"]))

    def test_verified_15m_model_alignment_is_price_and_time_checked(self):
        market = make_market()
        model = model_for(market)
        alignment = ENGINE.validate_model_market_alignment(model, market)
        self.assertTrue(alignment["passed"])
        self.assertEqual(alignment["type"], "SAME_VENUE")

    def test_cross_venue_model_requires_price_and_time_alignment(self):
        market = make_market()
        model = model_for(market, "OKX BTC-USDT-SWAP Futures 15m")
        model["last_price"] *= 1.003
        alignment = ENGINE.validate_model_market_alignment(model, market)
        self.assertFalse(alignment["passed"])
        self.assertEqual(alignment["type"], "BLOCKED")

    def test_missing_15m_model_provenance_is_blocked(self):
        market = make_market()
        model = model_for(market)
        model["data_source_by_timeframe"] = {}
        alignment = ENGINE.validate_model_market_alignment(model, market)
        self.assertFalse(alignment["passed"])

    def test_stale_news_blocks_directional_signal(self):
        market = make_market()
        stale = {"available": True, "block": False, "generated_at": "2020-01-01T00:00:00+00:00"}
        result = self.run_engine(model_for(market), market, news=stale)
        self.assertEqual(result["signal"], "WAIT")
        self.assertTrue(any("stale" in x.lower() for x in result["warnings"]))

    def test_news_snapshot_requires_timestamp(self):
        self.assertFalse(ENGINE.news_snapshot_is_fresh({"available": True, "block": False}))

    def test_institutional_profitability_gate_is_informational_not_a_signal_blocker(self):
        market = make_market()
        intelligence = {"signal_quality_gate": {"passed": False}}
        result = self.run_engine(model_for(market), market, intelligence=intelligence)
        self.assertEqual(result["signal"], "LONG")
        self.assertTrue(any("informational only" in x for x in result["warnings"]))

    def test_15m_derivative_freshness_helper(self):
        now = int(time.time() * 1000)
        rows = [{"timestamp": now - 60_000}, {"timestamp": now - 90 * 60_000}]
        fresh = ENGINE.fresh_15m_derivative_rows(rows, now_ms=now)
        self.assertEqual(len(fresh), 1)


if __name__ == "__main__":
    unittest.main()
