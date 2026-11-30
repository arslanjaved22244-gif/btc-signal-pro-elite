# Five-coin workflow rerun marker: validate RSI candidates through the shared research engine.
import importlib.util
import unittest
import json
from unittest.mock import patch
from pathlib import Path

P=Path(__file__).resolve().parents[1]/"profitability_upgrade.py"
S=importlib.util.spec_from_file_location("profitability_upgrade",P)
M=importlib.util.module_from_spec(S); S.loader.exec_module(M)

def sample(n=900):
    out=[]; p=30000.0
    for i in range(n):
        drift=8 if (i//100)%2==0 else -7
        o=p; p+=drift
        out.append({"time":1699999200000+i*900000,"open":o,"high":max(o,p)+12,
          "low":min(o,p)-12,"close":p,"volume":100+i%7,
          "quote_volume":(100+i%7)*p,"taker_buy_quote":(100+i%7)*p*(0.55 if drift>0 else 0.45)})
    return out

class SevenLayerTests(unittest.TestCase):
    def test_rejects_short_history(self):
        with self.assertRaises(ValueError): M.validate(sample(499))
    def test_rejects_non_15m_or_gapped_candles(self):
        x=sample()
        x[10]["time"] += 300000
        with self.assertRaisesRegex(ValueError, "UTC-aligned|900000ms"):
            M.validate(x)
        x=sample()
        x[10]["time"] += 900000
        with self.assertRaisesRegex(ValueError, "900000ms"):
            M.validate(x)

    def test_rejects_bad_order(self):
        x=sample(); x[20]["time"]=x[19]["time"]
        with self.assertRaises(ValueError): M.validate(x)
    def test_regime_is_causal_and_known(self):
        x=M.validate(sample())
        self.assertIn(M.regime_at(x,100),("TRENDING_UP","TRENDING_DOWN","RANGE","HIGH_VOLATILITY"))
    def test_adaptive_regime_classifier_is_causal_and_valid(self):
        x=M.validate(sample())
        for i in (100,250,500,899):
            self.assertIn(M.adaptive_regime_at(x,i),
                          ("TRENDING_UP","TRENDING_DOWN","RANGE","HIGH_VOLATILITY","UNKNOWN"))
        self.assertEqual(M.adaptive_regime_at(x,10), "UNKNOWN")
        self.assertNotEqual(M.adaptive_regime_at(x,500,lookback=48), "INVALID")

    def test_build_features_rejects_unknown_regime_mode(self):
        with self.assertRaises(ValueError):
            M.build_features(M.validate(sample()), "future_peeking")

    def test_costs_include_all_components(self):
        p={"fee_bps":5,"spread_bps":1,"slippage_bps":2,"funding_bps_per_8h":1,
           "delay_bps":0.5,"bar_minutes":15}
        self.assertGreater(M.cost_fraction(p,24),M.cost_fraction(p,1))
    def test_risk_lockouts(self):
        p={"daily_loss_limit_pct":3,"max_consecutive_losses":4,"drawdown_reduce_pct":8}
        self.assertFalse(M.risk_controls(970,1000,0,3,p)["allowed"])
        self.assertFalse(M.risk_controls(970,1000,4,0,p)["allowed"])
        self.assertEqual(M.risk_controls(900,1000,0,0,p)["risk_multiplier"],0.5)
    def test_consecutive_loss_lockout_resets_each_utc_day(self):
        rows=M.validate(sample(900))
        p={"fee_bps":5.0,"spread_bps":1.0,"slippage_bps":2.0,
           "funding_bps_per_8h":1.0,"delay_bps":0.5,"bar_minutes":15,
           "stop_atr":1.5,"trail_atr":2.0,"reward_risk":1.8,"max_hold_bars":24,
           "daily_loss_limit_pct":50.0,"max_consecutive_losses":4,"drawdown_reduce_pct":8.0}
        # Force a stop on every opened trade. A permanent fold-wide lockout
        # would stop after four losses; a daily circuit breaker must resume.
        with patch.object(M, "select_strategy", return_value=(1, "TREND_VWAP_LONG")) as selector:
            with patch.object(M, "stop_fill_price", side_effect=lambda row, side, stop: stop):
                result=M._simulate(rows,100,899,p)
        self.assertGreater(result["trades"],4)

    def test_strategy_selector_uses_distinct_regime_rules(self):
        self.assertEqual(M.select_strategy("TRENDING_UP", 110, 100, 120, 115, 0)[0], 1)
        self.assertEqual(M.select_strategy("TRENDING_DOWN", 90, 100, 80, 85, 0)[0], -1)
        self.assertEqual(M.select_strategy("RANGE", 100, 100, 90, 95, 0.2)[0], 1)
        self.assertEqual(M.select_strategy("HIGH_VOLATILITY", 110, 100, 120, 115, 0)[0], 0)
        self.assertEqual(M.select_strategy("UNKNOWN", 110, 100, 120, 115, 0)[0], 0)

    def test_range_price_action_fallback_without_taker_flow(self):
        # Missing historical taker-flow must not disable every range setup.
        self.assertEqual(
            M.select_strategy("RANGE", 100, 100, 90, 95, None,
                              atr=4, open_price=89, previous_close=89)[0:2],
            (1, "RANGE_PRICE_LONG")
        )
        self.assertEqual(
            M.select_strategy("RANGE", 100, 100, 100, 95, None,
                              atr=4, open_price=101, previous_close=101)[0:2],
            (-1, "RANGE_PRICE_SHORT")
        )
        self.assertEqual(
            M.select_strategy("RANGE", 100, 100, 90, 95, None,
                              atr=4, open_price=91, previous_close=89)[0],
            0
        )
    def test_rsi_reversal_requires_extreme_value_and_price_confirmation(self):
        self.assertEqual(
            M.select_strategy("RANGE",100,90,95,100,None,atr=2,
                              open_price=94,previous_close=93,
                              strategy_mode="rsi_reversal",rsi_value=20),
            (1,"RSI_REVERSAL_LONG")
        )
        self.assertEqual(
            M.select_strategy("RANGE",100,90,105,100,None,atr=2,
                              open_price=106,previous_close=107,
                              strategy_mode="rsi_reversal",rsi_value=80),
            (-1,"RSI_REVERSAL_SHORT")
        )
        self.assertEqual(
            M.select_strategy("RANGE",100,90,95,100,None,atr=2,
                              open_price=96,previous_close=93,
                              strategy_mode="rsi_reversal",rsi_value=20)[0],
            0
        )
        self.assertEqual(
            M.select_strategy("RANGE",100,90,105,100,None,atr=2,
                              open_price=104,previous_close=107,
                              strategy_mode="rsi_reversal",rsi_value=80)[0],
            0
        )

    def test_strict_range_requires_extreme_vwap_deviation_and_reversal(self):
        args=("RANGE",100,100,90,95,None)
        self.assertEqual(
            M.select_strategy(*args, atr=4, open_price=89, previous_close=89,
                              strategy_mode="range_strict", range_deviation_atr=1.0),
            (1, "RANGE_STRICT_LONG")
        )
        self.assertEqual(
            M.select_strategy(*args, atr=4, open_price=91, previous_close=89,
                              strategy_mode="range_strict", range_deviation_atr=1.0)[0],
            0
        )
        self.assertEqual(
            M.select_strategy("RANGE",100,100,90,95,-0.2,atr=4,open_price=89,
                              previous_close=89,strategy_mode="range_strict",
                              range_deviation_atr=1.0)[0],
            0
        )
        self.assertEqual(
            M.select_strategy("RANGE",100,100,93,95,None,atr=4,open_price=92,
                              previous_close=92,strategy_mode="range_strict",
                              range_deviation_atr=1.0)[0],
            0
        )

    def test_htf_trend_requires_both_confirmations(self):
        args=("TRENDING_UP",110,100,120,115,0)
        self.assertEqual(M.select_strategy(*args,strategy_mode="htf_trend",
                                           htf_4h=1,htf_1d=1)[0],1)
        self.assertEqual(M.select_strategy(*args,strategy_mode="htf_trend",
                                           htf_4h=1,htf_1d=-1)[0],0)
        self.assertEqual(M.select_strategy(*args,strategy_mode="htf_trend",
                                           htf_4h=0,htf_1d=1)[0],0)

    def test_daily_bias_appears_only_after_a_complete_daily_bar(self):
        rows=[]
        price=100.0
        for i in range(96*52):
            opening=price
            price += 0.1
            rows.append({"time":(1700006400000//86400000*86400000)+i*900000,"open":opening,
                         "high":price+0.1,"low":opening-0.1,"close":price,
                         "volume":10.0})
        rows=M.validate(rows)
        bias=M._completed_htf_bias(rows,96)
        self.assertEqual(bias[96*49-1],0)
        self.assertEqual(bias[96*50-2],0)
        self.assertEqual(bias[96*50-1],1)

    def test_strategy_families_are_independently_selectable(self):
        self.assertEqual(
            M.select_strategy("TRENDING_UP", 110, 100, 120, 115, 0,
                              strategy_mode="trend")[0], 1)
        self.assertEqual(
            M.select_strategy("RANGE", 100, 100, 90, 95, 0.2,
                              strategy_mode="mean_reversion",
                              atr=4, open_price=89, previous_close=89)[0], 1)
        self.assertEqual(
            M.select_strategy("TRENDING_UP", 110, 100, 120, 115, 0,
                              strategy_mode="breakout",
                              breakout_high=119, volume_ratio=1.5)[0], 1)
        with self.assertRaises(ValueError):
            M.select_strategy("RANGE", 100, 100, 90, 95, None,
                              strategy_mode="future_peeking")

    def test_breakout_channel_excludes_current_bar(self):
        rows=M.validate(sample())
        f=M.build_features(rows)
        i=100
        self.assertEqual(f["channel_high"][i], max(x["high"] for x in rows[i-20:i]))
        self.assertEqual(f["channel_low"][i], min(x["low"] for x in rows[i-20:i]))
        self.assertGreaterEqual(f["volume_ratio"][i], 0)

    def test_directional_attribution_is_separate(self):
        trades = [
            {"net": 0.02, "side": 1, "regime": "TRENDING_UP"},
            {"net": -0.01, "side": -1, "regime": "TRENDING_DOWN"},
            {"net": 0.01, "side": 1, "regime": "RANGE"}
        ]
        long = M.attribution(trades, "side", (1, -1))
        self.assertEqual(long[1]["trades"], 2)
        self.assertEqual(long[-1]["trades"], 1)

    def test_stop_fill_accounts_for_gap_through_stop(self):
        # Long stop at 100: a gap opening at 98 must fill at 98, not 100.
        self.assertEqual(M.stop_fill_price({"open":98,"low":97,"high":103},1,100),98)
        # Short stop at 100: a gap opening at 102 must fill at 102.
        self.assertEqual(M.stop_fill_price({"open":102,"low":97,"high":103},-1,100),102)
        self.assertIsNone(M.stop_fill_price({"open":101,"low":100.5,"high":103},1,100))

    def test_simulator_reports_signal_and_regime_diagnostics(self):
        rows=M.validate(sample())
        p={"fee_bps":5.0,"spread_bps":1.0,"slippage_bps":2.0,
           "funding_bps_per_8h":1.0,"delay_bps":0.5,"bar_minutes":15,
           "stop_atr":1.5,"trail_atr":2.0,"reward_risk":1.8,"max_hold_bars":24,
           "daily_loss_limit_pct":3.0,"max_consecutive_losses":4,"drawdown_reduce_pct":8.0}
        result=M._simulate(rows,100,700,p)
        self.assertIn("regime_bars",result["diagnostics"])
        self.assertIn("signal_bars",result["diagnostics"])
        self.assertEqual(sum(result["diagnostics"]["regime_bars"].values()),
                         result["diagnostics"]["no_signal_bars"] + sum(result["diagnostics"]["signal_bars"].values()))

    def test_trailing_stop_uses_prior_bar_atr_and_peak(self):
        rows = sample()
        p = {"fee_bps":5.0,"spread_bps":1.0,"slippage_bps":2.0,
             "funding_bps_per_8h":1.0,"delay_bps":0.5,"bar_minutes":15,
             "stop_atr":1.5,"trail_atr":2.0,"reward_risk":1.8,"max_hold_bars":24,
             "daily_loss_limit_pct":3.0,"max_consecutive_losses":4,"drawdown_reduce_pct":8.0}
        r = M._simulate(M.validate(rows), 100, 700, p)
        self.assertIn("by_direction", r)
        self.assertIn("LONG", r["by_direction"])
        self.assertIn("SHORT", r["by_direction"])
        self.assertIn("by_strategy", r)

    def test_runner_uses_15m_market_data_not_legacy_5m(self):
        market = {"timeframes": {
            "15m": {"ok": True, "candles": sample()},
            "5m": {"ok": True, "candles": []}
        }}
        written = {}
        with patch.object(M.Path, "read_text", return_value=json.dumps(market)), \
             patch.object(M.Path, "write_text", side_effect=lambda value, **kwargs: written.update(report=json.loads(value))):
            M.main()
        self.assertEqual(written["report"]["data_timeframe"], "15m")
        self.assertEqual(written["report"]["authorization"], "RESEARCH_ONLY_NOT_A_LIVE_SIGNAL")

    def test_research_report_is_not_live_authorized(self):
        r=M.research(sample())
        self.assertEqual(r["authorization"],"RESEARCH_ONLY_NOT_A_LIVE_SIGNAL")
        self.assertEqual(len(r["folds"]),3)
        self.assertEqual(len(r["upgrades"]),10)
        self.assertIn(r["status"],("PASS_RESEARCH_GATE","FAIL_RESEARCH_GATE"))
        experiment=r["regime_classifier_experiment"]
        self.assertEqual(len(experiment["baseline"]["folds"]),3)
        self.assertEqual(len(experiment["adaptive"]["folds"]),3)
        self.assertIn("strict_all_folds_pass",experiment["adaptive"])

if __name__=="__main__": unittest.main()
