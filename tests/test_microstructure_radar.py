import importlib.util
import unittest
from pathlib import Path

MODULE = Path(__file__).resolve().parents[1] / "signal_engine.py"
SPEC = importlib.util.spec_from_file_location("signal_engine", MODULE)
ENGINE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(ENGINE)


def market(closes, cvd):
    rows = [{"open": p, "high": p + 2, "low": p - 2, "close": p,
             "volume": 10, "time": 1700000000000 + i * 900000}
            for i, p in enumerate(closes)]
    return {"timeframes": {"15m": {"ok": True, "candles": rows}},
            "derived": {"cvd_base": cvd}}


class MicrostructureRadarTests(unittest.TestCase):
    def test_bearish_flow_divergence(self):
        r = ENGINE.microstructure_radar(market([100+i for i in range(13)], -5),
                                        funding_pct=0.04, oi_change_pct=0.8, taker_ratio=0.7)
        self.assertEqual(r["divergence"], "BEARISH_FLOW_DIVERGENCE")
        self.assertEqual(r["authorization"], "OBSERVATIONAL_ONLY_NO_SIGNAL_OVERRIDE")
        self.assertTrue(r["signals"])

    def test_bullish_flow_divergence(self):
        r = ENGINE.microstructure_radar(market([112-i for i in range(13)], 5), taker_ratio=1.3)
        self.assertEqual(r["divergence"], "BULLISH_FLOW_DIVERGENCE")

    def test_insufficient_history(self):
        self.assertEqual(ENGINE.microstructure_radar(market([100, 101], 2))["status"],
                         "INSUFFICIENT_DATA")

    def test_flat_market(self):
        r = ENGINE.microstructure_radar(market([100]*13, 0))
        self.assertEqual(r["divergence"], "NO_CLEAR_PRICE_FLOW_DIVERGENCE")


if __name__ == "__main__":
    unittest.main()
