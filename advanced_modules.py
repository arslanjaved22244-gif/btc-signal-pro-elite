#!/usr/bin/env python3
"""Technical intelligence, chronological cost-aware backtest and 10x risk calculator."""
import json, math, os
from datetime import datetime, timezone

def load(p):
    try:
        with open(p, encoding="utf-8") as f: return json.load(f)
    except (OSError, ValueError): return {}

def ema(xs, n):
    if not xs: return []
    a=2/(n+1); out=[xs[0]]
    for x in xs[1:]: out.append(a*x+(1-a)*out[-1])
    return out

def rsi(xs, n=14):
    if len(xs)<n+1: return None
    ds=[xs[i]-xs[i-1] for i in range(1,len(xs))]
    g=sum(max(x,0) for x in ds[:n])/n; l=sum(max(-x,0) for x in ds[:n])/n
    for x in ds[n:]:
        g=(g*(n-1)+max(x,0))/n; l=(l*(n-1)+max(-x,0))/n
    return 100 if l==0 and g else 50 if l==0 else 100-100/(1+g/l)

def macd(xs):
    if len(xs)<35: return {}
    fast,slow=ema(xs,12),ema(xs,26); line=[a-b for a,b in zip(fast,slow)]
    sig=ema(line,9)
    return {"macd":round(line[-1],4),"signal":round(sig[-1],4),
            "histogram":round(line[-1]-sig[-1],4),
            "bullish":line[-1]>sig[-1],"cross_up":len(line)>1 and line[-2]<=sig[-2] and line[-1]>sig[-1],
            "cross_down":len(line)>1 and line[-2]>=sig[-2] and line[-1]<sig[-1]}

def structure(rows, lookback=3):
    highs=[x["high"] for x in rows]; lows=[x["low"] for x in rows]
    sh=[]; sl=[]
    for i in range(lookback,len(rows)-lookback):
        if highs[i]==max(highs[i-lookback:i+lookback+1]): sh.append((i,highs[i]))
        if lows[i]==min(lows[i-lookback:i+lookback+1]): sl.append((i,lows[i]))
    last=rows[-1]["close"]
    prev_h=sh[-1][1] if sh else None; prev_l=sl[-1][1] if sl else None
    prior_h=sh[-2][1] if len(sh)>1 else None; prior_l=sl[-2][1] if len(sl)>1 else None
    trend="RANGE"
    if prev_h is not None and prev_l is not None:
        if prior_h is not None and prior_l is not None and prev_h>prior_h and prev_l>prior_l: trend="UPTREND"
        elif prior_h is not None and prior_l is not None and prev_h<prior_h and prev_l<prior_l: trend="DOWNTREND"
    event="NONE"
    if prev_h is not None and last>prev_h: event="BULLISH_BOS"
    elif prev_l is not None and last<prev_l: event="BEARISH_BOS"
    return {"trend":trend,"event":event,"last_swing_high":prev_h,"last_swing_low":prev_l,
            "note":"Confirmed pivots use candles on both sides; most recent pivot is delayed by the confirmation window."}

def indicators(rows):
    if len(rows)<205: return {"available":False}
    c=[x["close"] for x in rows]; e50=ema(c,50)[-1]; e200=ema(c,200)[-1]; m=macd(c)
    tr=[]
    for p,x in zip(rows[:-1],rows[1:]):
        tr.append(max(x["high"]-x["low"],abs(x["high"]-p["close"]),abs(x["low"]-p["close"])))
    av=sum(tr[-14:])/14 if len(tr)>=14 else None
    return {"available":True,"ema50":round(e50,2),"ema200":round(e200,2),
            "rsi14":round(rsi(c),2) if rsi(c) is not None else None,
            "macd":m,"structure":structure(rows),
            "volatility_atr14":round(av,2) if av is not None else None,
            "atr_pct":round(av/c[-1]*100,4) if av and c[-1] else None}

def market_regime(rows, end_index, lookback=48):
    """Classify regime using only candles available at the decision point."""
    window = rows[max(0, end_index-lookback+1):end_index+1]
    if len(window) < 20:
        return "UNKNOWN"
    closes = [float(x["close"]) for x in window]
    changes = [b/a-1 for a,b in zip(closes[:-1],closes[1:]) if a]
    if len(changes) < 10:
        return "UNKNOWN"
    mean = sum(changes)/len(changes)
    variance = sum((x-mean)**2 for x in changes)/len(changes)
    vol = math.sqrt(variance)
    net_move = closes[-1]/closes[0]-1 if closes[0] else 0
    # Directional efficiency avoids labelling noisy high-volatility moves as trends.
    path = sum(abs(b-a) for a,b in zip(closes[:-1],closes[1:]))
    efficiency = abs(closes[-1]-closes[0])/path if path else 0
    if vol >= 0.003:
        return "HIGH_VOLATILITY"
    if efficiency >= 0.42 and abs(net_move) >= 0.008:
        return "TRENDING_UP" if net_move > 0 else "TRENDING_DOWN"
    return "RANGE"


def _trade_stats(values):
    wins = [x for x in values if x > 0]
    losses = [x for x in values if x <= 0]
    gross_win, gross_loss = sum(wins), abs(sum(losses))
    return {
        "trades": len(values),
        "win_rate_pct": round(len(wins)/len(values)*100, 2) if values else None,
        "net_return_compounded_pct": round((math.prod(1+x for x in values)-1)*100, 3) if values else 0.0,
        "profit_factor": round(gross_win/gross_loss, 3) if gross_loss else (None if not gross_win else "UNDEFINED_NO_LOSSES"),
        "average_trade_pct": round(sum(values)/len(values)*100, 4) if values else None,
        "expectancy_pct": round(sum(values)/len(values)*100, 4) if values else None
    }


def backtest(rows, fee=0.0005, slip=0.0002):
    """Fixed EMA/MACD strategy; only the untouched chronological final 20% is scored."""
    n = len(rows)
    if n < 300:
        return {"status": "INSUFFICIENT_DATA", "candles": n, "minimum": 300}
    train_end = int(n*0.60)
    validation_end = int(n*0.80)
    test_start = validation_end
    closes = [float(x["close"]) for x in rows]
    e50, e200 = ema(closes,50), ema(closes,200)
    momentum = macd_series(closes)
    position = 0
    entry = 0.0
    trades = []
    equity = peak = 1.0
    max_dd = 0.0
    regime_results = {}
    def close_trade(exit_price, side, entry_price, regime):
        gross = (exit_price/entry_price-1)*side
        net = gross-2*fee
        trades.append({"side": "LONG" if side == 1 else "SHORT", "net": net, "regime": regime})
        equity_factor = max(0.000001, 1+net)
        return net, equity_factor
    # All signals use the previous completed candle; fills occur at the next open.
    for i in range(max(test_start+1,201), n):
        prev = i-1
        desired = 1 if closes[prev] > e50[prev] > e200[prev] and momentum[prev] > 0 else (
            -1 if closes[prev] < e50[prev] < e200[prev] and momentum[prev] < 0 else 0)
        regime = market_regime(rows, prev)
        px = float(rows[i]["open"])
        if position and desired != position:
            exit_px = px*(1-slip if position == 1 else 1+slip)
            net, factor = close_trade(exit_px, position, entry, regime)
            equity *= factor
            peak = max(peak,equity)
            max_dd = max(max_dd,(peak-equity)/peak)
            position = 0
        if not position and desired:
            entry = px*(1+slip if desired == 1 else 1-slip)
            position = desired
    if position:
        last_regime = market_regime(rows,n-1)
        px = float(rows[-1]["close"])*(1-slip if position == 1 else 1+slip)
        net, factor = close_trade(px,position,entry,last_regime)
        equity *= factor
        peak = max(peak,equity)
        max_dd = max(max_dd,(peak-equity)/peak)
    long_values = [t["net"] for t in trades if t["side"] == "LONG"]
    short_values = [t["net"] for t in trades if t["side"] == "SHORT"]
    by_regime = {}
    for label in sorted(set(t["regime"] for t in trades)):
        by_regime[label] = _trade_stats([t["net"] for t in trades if t["regime"] == label])
    all_stats = _trade_stats([t["net"] for t in trades])
    pf = all_stats["profit_factor"]
    passed = (len(trades) >= 30 and isinstance(pf,(int,float)) and pf > 1.0
              and all_stats["net_return_compounded_pct"] > 0 and max_dd < 0.15)
    return {
        "status": "COMPLETED",
        "method": "Chronological 60% development / 20% validation / untouched final 20% holdout; fixed EMA50/EMA200 plus MACD rules; next-open execution",
        "total_candles": n, "training_candles": train_end,
        "validation_candles": validation_end-train_end,
        "test_candles": n-test_start, "test_start_index": test_start,
        "test_start_time": rows[test_start]["time"],
        **all_stats,
        "net_return_pct": all_stats["net_return_compounded_pct"],
        "max_drawdown_pct": round(max_dd*100,2),
        "long": _trade_stats(long_values), "short": _trade_stats(short_values),
        "by_exit_regime": by_regime,
        "profitability_gate": {
            "status": "PASS" if passed else "FAIL",
            "minimum_trades": 30, "minimum_profit_factor_exclusive": 1.0,
            "minimum_net_return_pct_exclusive": 0,
            "maximum_drawdown_pct_exclusive": 15,
            "reason": "All thresholds must pass on the untouched holdout; insufficient trades or undefined profit factor is FAIL."
        },
        "fee_per_side_pct": fee*100, "slippage_per_side_pct": slip*100,
        "round_trip_cost_pct": 2*(fee+slip)*100,
        "warning": "Illustrative OHLCV simulation; funding, partial fills, liquidation, latency and intrabar stop execution are not modeled. This is not proof of future profitability."
    }

def cost_stress_test(rows):
    """Evaluate frozen signals under higher costs; never retune on the test window."""
    scenarios = []
    for fee, slip in ((0.0005,0.0002),(0.00075,0.0005),(0.001,0.001)):
        result = backtest(rows, fee=fee, slip=slip)
        scenarios.append({
            "fee_per_side_bps": round(fee*10000,2),
            "slippage_per_side_bps": round(slip*10000,2),
            "round_trip_cost_bps": round(2*(fee+slip)*10000,2),
            "trades": result.get("trades"),
            "net_return_pct": result.get("net_return_pct"),
            "profit_factor": result.get("profit_factor"),
            "profitability_gate": result.get("profitability_gate",{}).get("status"),
            "status": result.get("status")
        })
    return {"method":"Same frozen rules and holdout; no parameter retuning across cost scenarios",
            "scenarios":scenarios,
            "warning":"Higher-cost simulations are stress tests, not a forecast."}


def macd_series(xs):
    a,b=ema(xs,12),ema(xs,26); line=[x-y for x,y in zip(a,b)]; sig=ema(line,9)
    return [x-y for x,y in zip(line,sig)]

def risk_calc(sig, equity):
    r=sig.get("risk_levels",{}); entry=r.get("entry_reference"); stop=r.get("stop_loss")
    lev=10
    if not equity or not entry or not stop or sig.get("signal") not in ("LONG","SHORT"):
        return {"status":"WAIT_OR_EQUITY_REQUIRED","leverage_cap":lev,"equity_usdt":equity,
                "note":"Set GitHub secret RISK_EQUITY_USDT for account-specific sizing. No balance is assumed."}
    risk_fraction=float(os.getenv("RISK_FRACTION","0.01")); risk_amt=equity*risk_fraction
    dist=abs(entry-stop); qty=risk_amt/dist if dist else 0; notional=qty*entry
    margin=notional/lev; loss_pct=dist/entry*100
    return {"status":"CALCULATED","leverage_cap":lev,"equity_usdt":equity,
            "risk_fraction_pct":risk_fraction*100,"max_planned_loss_usdt":round(risk_amt,2),
            "entry":entry,"stop":stop,"stop_distance_pct":round(loss_pct,4),
            "position_qty_btc":round(qty,6),"notional_usdt":round(notional,2),
            "estimated_initial_margin_usdt":round(margin,2),
            "effective_leverage":round(notional/equity,2),
            "note":"Sizing estimate, not an exchange liquidation-price calculation. Fees, funding, maintenance margin and slippage can increase loss."}

def main():
    market=load("market_data.json"); signal=load("signal_result.json")
    eq=float(os.getenv("RISK_EQUITY_USDT","0") or 0) or None
    tf={}
    for k,v in market.get("timeframes",{}).items():
        if v.get("ok"): tf[k]=indicators(v.get("candles",[]))
    rows=market.get("timeframes",{}).get("15m",{}).get("candles",[])
    # Run the same frozen 15m rules independently on every required USD-M symbol.
    # No symbol is selected or retuned using its holdout result.
    symbol_backtests = {}
    for symbol in ("BTCUSDT","ETHUSDT","BNBUSDT","SOLUSDT","XRPUSDT"):
        item = market.get("symbols",{}).get(symbol,{})
        symbol_rows = item.get("timeframes",{}).get("15m",{}).get("candles",[])
        symbol_backtests[symbol] = backtest(symbol_rows)
    result={"generated_at":datetime.now(timezone.utc).isoformat(),"timeframe_indicators":tf,
            "backtest_15m":backtest(rows),"cost_stress_15m":cost_stress_test(rows),
            "five_symbol_frozen_rule_backtests_15m":symbol_backtests,
            "five_symbol_gate_summary":{
                "symbols_tested":len(symbol_backtests),
                "symbols_with_completed_holdout":sum(1 for x in symbol_backtests.values() if x.get("status")=="COMPLETED"),
                "symbols_passing_profitability_gate":sum(1 for x in symbol_backtests.values() if x.get("profitability_gate",{}).get("status")=="PASS"),
                "method":"Same fixed EMA50/EMA200 plus MACD rules and cost assumptions on each symbol; no holdout tuning.",
                "warning":"Independent symbol tests are not a combined portfolio backtest. A PASS on one symbol does not validate another."
            },
            "risk_10x":risk_calc(signal,eq),
            "execution":"MANUAL_ONLY_NO_ORDERS"}
    with open("advanced_metrics.json","w",encoding="utf-8") as f: json.dump(result,f,indent=2)
    print(json.dumps({"indicators":list(tf),"backtest":result["backtest_15m"],
                      "five_symbol_gate_summary":result["five_symbol_gate_summary"],
                      "risk":result["risk_10x"]},indent=2))
if __name__=="__main__": main()
