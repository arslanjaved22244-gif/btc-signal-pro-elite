import importlib.util
import unittest
from pathlib import Path

P=Path(__file__).resolve().parents[1]/"profitability_upgrade.py"
S=importlib.util.spec_from_file_location("profitability_upgrade",P)
M=importlib.util.module_from_spec(S); S.loader.exec_module(M)

def sample(n=900):
    out=[]; p=30000.0
    for i in range(n):
        drift=8 if (i//100)%2==0 else -7
        o=p; p+=drift
        out.append({"time":1700000000000+i*300000,"open":o,"high":max(o,p)+12,
          "low":min(o,p)-12,"close":p,"volume":100+i%7,
          "quote_volume":(100+i%7)*p,"taker_buy_quote":(100+i%7)*p*(0.55 if drift>0 else 0.45)})
    return out

class SevenLayerTests(unittest.TestCase):
    def test_rejects_short_history(self):
        with self.assertRaises(ValueError): M.validate(sample(499))
    def test_rejects_bad_order(self):
        x=sample(); x[20]["time"]=x[19]["time"]
        with self.assertRaises(ValueError): M.validate(x)
    def test_regime_is_causal_and_known(self):
        x=M.validate(sample())
        self.assertIn(M.regime_at(x,100),("TRENDING_UP","TRENDING_DOWN","RANGE","HIGH_VOLATILITY"))
    def test_costs_include_all_components(self):
        p={"fee_bps":5,"spread_bps":1,"slippage_bps":2,"funding_bps_per_8h":1,
           "delay_bps":0.5,"bar_minutes":5}
        self.assertGreater(M.cost_fraction(p,24),M.cost_fraction(p,1))
    def test_risk_lockouts(self):
        p={"daily_loss_limit_pct":3,"max_consecutive_losses":4,"drawdown_reduce_pct":8}
        self.assertFalse(M.risk_controls(970,1000,0,3,p)["allowed"])
        self.assertFalse(M.risk_controls(970,1000,4,0,p)["allowed"])
        self.assertEqual(M.risk_controls(900,1000,0,0,p)["risk_multiplier"],0.5)
    def test_research_report_is_not_live_authorized(self):
        r=M.research(sample())
        self.assertEqual(r["authorization"],"RESEARCH_ONLY_NOT_A_LIVE_SIGNAL")
        self.assertEqual(len(r["folds"]),3)
        self.assertEqual(len(r["upgrades"]),7)
        self.assertIn(r["status"],("PASS_RESEARCH_GATE","FAIL_RESEARCH_GATE"))

if __name__=="__main__": unittest.main()
