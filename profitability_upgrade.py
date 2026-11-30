#!/usr/bin/env python3
"""Seven-layer profitability research overlay. Research only; never places orders."""
import json
import math
from pathlib import Path
from datetime import datetime, timezone


def _rsi(values, period=14):
    """Causal Wilder RSI; each output uses only values through that index."""
    out = [None] * len(values)
    if len(values) <= period:
        return out
    gains, losses = [], []
    for i in range(1, len(values)):
        change = float(values[i]) - float(values[i-1])
        gains.append(max(change, 0.0))
        losses.append(max(-change, 0.0))
        if i == period:
            avg_gain = sum(gains[-period:]) / period
            avg_loss = sum(losses[-period:]) / period
        elif i > period:
            avg_gain = (avg_gain * (period - 1) + gains[-1]) / period
            avg_loss = (avg_loss * (period - 1) + losses[-1]) / period
        else:
            continue
        out[i] = 100.0 if avg_loss == 0 else 100.0 - 100.0 / (1.0 + avg_gain / avg_loss)
    return out


def _ema(values, period):
    alpha = 2.0 / (period + 1.0)
    out = []
    for value in values:
        out.append(float(value) if not out else alpha * float(value) + (1-alpha) * out[-1])
    return out


def _atr(rows, period=14):
    out = [None] * len(rows)
    tr = []
    for i, row in enumerate(rows):
        prev = float(rows[i-1]["close"]) if i else float(row["open"])
        tr.append(max(float(row["high"])-float(row["low"]),
                      abs(float(row["high"])-prev), abs(float(row["low"])-prev)))
        if i >= period-1:
            out[i] = sum(tr[-period:])/period
    return out


def validate(rows):
    if not isinstance(rows, list) or len(rows) < 500:
        raise ValueError("At least 500 chronological closed candles are required")
    clean, last = [], None
    for row in rows:
        item = {k: float(row[k]) for k in ("open","high","low","close","volume")}
        stamp = int(row["time"])
        if not all(math.isfinite(v) for v in item.values()):
            raise ValueError("Non-finite OHLCV")
        if min(item[k] for k in ("open","high","low","close")) <= 0 or item["volume"] < 0:
            raise ValueError("Invalid OHLCV")
        if item["high"] < max(item["open"],item["close"],item["low"]) or item["low"] > min(item["open"],item["close"]):
            raise ValueError("Invalid candle range")
        # Enforce the actual strategy contract: native UTC-aligned 15m bars.
        # Strictly increasing timestamps alone would still accept 5m/1h data or gaps.
        if stamp % 900000 != 0:
            raise ValueError("15m candle open times must be UTC-aligned")
        if last is not None and stamp - last != 900000:
            raise ValueError("15m candles must be contiguous with exactly 900000ms spacing")
        last = stamp
        clean.append({**item,"time":stamp, **({"quote_volume":float(row["quote_volume"])} if row.get("quote_volume") is not None else {}),
                      **({"taker_buy_quote":float(row["taker_buy_quote"])} if row.get("taker_buy_quote") is not None else {})})
    return clean


def regime_at(rows, i, lookback=48):
    """Causal regime classifier: only bars <= i are read."""
    w = rows[max(0,i-lookback+1):i+1]
    if len(w) < 20:
        return "UNKNOWN"
    c = [x["close"] for x in w]
    returns = [b/a-1 for a,b in zip(c[:-1],c[1:]) if a]
    if len(returns) < 10:
        return "UNKNOWN"
    mean = sum(returns)/len(returns)
    vol = math.sqrt(sum((x-mean)**2 for x in returns)/len(returns))
    path = sum(abs(b-a) for a,b in zip(c[:-1],c[1:]))
    efficiency = abs(c[-1]-c[0])/path if path else 0
    move = c[-1]/c[0]-1
    if vol >= 0.003:
        return "HIGH_VOLATILITY"
    if efficiency >= 0.42 and abs(move) >= 0.008:
        return "TRENDING_UP" if move > 0 else "TRENDING_DOWN"
    return "RANGE"


def adaptive_regime_at(rows, i, lookback=48):
    """Pre-registered causal alternative: volatility-scaled move threshold.

    Uses only the current and preceding lookback bars. It relaxes the fixed
    0.8% move threshold only when realized volatility implies a smaller
    statistically meaningful move; efficiency still filters choppy paths.
    """
    w = rows[max(0,i-lookback+1):i+1]
    if len(w) < 20:
        return "UNKNOWN"
    closes = [x["close"] for x in w]
    returns = [b/a-1 for a,b in zip(closes[:-1],closes[1:]) if a]
    if len(returns) < 10:
        return "UNKNOWN"
    mean = sum(returns)/len(returns)
    vol = math.sqrt(sum((x-mean)**2 for x in returns)/len(returns))
    path = sum(abs(b-a) for a,b in zip(closes[:-1],closes[1:]))
    efficiency = abs(closes[-1]-closes[0])/path if path else 0.0
    move = closes[-1]/closes[0]-1
    if vol >= 0.003:
        return "HIGH_VOLATILITY"
    adaptive_move_floor = max(0.003, vol * math.sqrt(len(returns)) * 0.65)
    if efficiency >= 0.32 and abs(move) >= adaptive_move_floor:
        return "TRENDING_UP" if move > 0 else "TRENDING_DOWN"
    return "RANGE"


def _completed_htf_bias(rows, bars_per_htf):
    """Map EMA20/EMA50 bias from fully closed UTC HTF bars onto 15m rows.

    A higher-timeframe value becomes visible only on the final 15m candle
    belonging to that complete UTC bucket; no partial HTF candle is read.
    """
    groups = {}
    for i, row in enumerate(rows):
        bucket = int(row["time"]) // (bars_per_htf * 900000)
        groups.setdefault(bucket, []).append((i, row))
    complete = []
    for bucket in sorted(groups):
        group = groups[bucket]
        if len(group) != bars_per_htf:
            continue
        first_i, first = group[0]
        if first["time"] % (bars_per_htf * 900000):
            continue
        if any(group[k][1]["time"] != first["time"] + k * 900000
               for k in range(bars_per_htf)):
            continue
        complete.append((group[-1][0], float(group[-1][1]["close"])))
    bias = [0] * len(rows)
    closes = [x[1] for x in complete]
    fast, slow = _ema(closes, 20), _ema(closes, 50)
    current = 0
    cursor = 0
    for i in range(len(rows)):
        while cursor < len(complete) and complete[cursor][0] <= i:
            if cursor >= 49:
                current = 1 if fast[cursor] > slow[cursor] else -1 if fast[cursor] < slow[cursor] else 0
            cursor += 1
        bias[i] = current
    return bias


def build_features(rows, regime_mode="baseline"):
    closes = [x["close"] for x in rows]
    fast, slow = _ema(closes,12), _ema(closes,48)
    atr = _atr(rows)
    classifier = adaptive_regime_at if regime_mode == "adaptive" else regime_at
    if regime_mode not in ("baseline", "adaptive"):
        raise ValueError("Unknown regime_mode")
    regimes = [classifier(rows,i) for i in range(len(rows))]
    vwap = [None]*len(rows)
    delta = [None]*len(rows)
    channel_high = [None]*len(rows)
    channel_low = [None]*len(rows)
    volume_ratio = [None]*len(rows)
    for i in range(len(rows)):
        w = rows[max(0,i-19):i+1]
        q = [x.get("quote_volume",x["close"]*x["volume"]) for x in w]
        v = sum(q)
        vwap[i] = sum(x["close"]*qj for x,qj in zip(w,q))/v if v else closes[i]
        if all("taker_buy_quote" in x for x in w):
            total = sum(q)
            buy = sum(x["taker_buy_quote"] for x in w)
            delta[i] = (2*buy-total)/total if total else 0.0
        prior = rows[max(0,i-20):i]
        if len(prior) >= 20:
            channel_high[i] = max(float(x["high"]) for x in prior)
            channel_low[i] = min(float(x["low"]) for x in prior)
            avg_volume = sum(float(x["volume"]) for x in prior) / len(prior)
            volume_ratio[i] = float(rows[i]["volume"]) / avg_volume if avg_volume > 0 else 0.0
    htf_4h = _completed_htf_bias(rows, 16)
    htf_1d = _completed_htf_bias(rows, 96)
    rsi = _rsi(closes, 14)
    return {"fast":fast,"slow":slow,"atr":atr,"regime":regimes,"vwap":vwap,
            "taker_delta":delta,"channel_high":channel_high,"channel_low":channel_low,
            "volume_ratio":volume_ratio,"rsi":rsi,"htf_4h":htf_4h,"htf_1d":htf_1d}


def select_strategy(regime, fast, slow, close, vwap, taker_delta,
                    atr=None, open_price=None, previous_close=None,
                    strategy_mode="ensemble", breakout_high=None, breakout_low=None,
                    volume_ratio=None, htf_4h=0, htf_1d=0,
                    range_deviation_atr=None, rsi_value=None,
                    rsi_oversold=25.0, rsi_overbought=75.0):
    """Causal strategy variants; entries are evaluated at close and filled next open."""
    if strategy_mode == "htf_trend":
        strategy_mode = "trend"
        htf_confirmed = True
    else:
        htf_confirmed = False
    if strategy_mode not in ("ensemble", "trend", "mean_reversion", "breakout", "range_strict", "rsi_reversal"):
        raise ValueError("Unknown strategy_mode")
    if strategy_mode in ("ensemble", "trend"):
        if regime == "TRENDING_UP" and fast > slow and close > vwap and (not htf_confirmed or (htf_4h == 1 and htf_1d == 1)):
            return 1, "TREND_VWAP_LONG"
        if regime == "TRENDING_DOWN" and fast < slow and close < vwap and (not htf_confirmed or (htf_4h == -1 and htf_1d == -1)):
            return -1, "TREND_VWAP_SHORT"
    if strategy_mode in ("ensemble", "mean_reversion") and regime == "RANGE":
        if taker_delta is not None:
            if close < vwap and taker_delta > 0.08:
                return 1, "RANGE_FLOW_LONG"
            if close > vwap and taker_delta < -0.08:
                return -1, "RANGE_FLOW_SHORT"
        if atr is not None and atr > 0 and open_price is not None and previous_close is not None:
            deviation = (0.50 if strategy_mode == "mean_reversion" else 0.25) * atr
            if close < vwap - deviation and close > open_price and close > previous_close:
                return 1, "RANGE_PRICE_LONG"
            if close > vwap + deviation and close < open_price and close < previous_close:
                return -1, "RANGE_PRICE_SHORT"
    if strategy_mode == "rsi_reversal" and rsi_value is not None and open_price is not None and previous_close is not None:
        # Extreme RSI plus two-candle price reversal; no intrabar lookahead.
        if rsi_value <= rsi_oversold and close > open_price and close > previous_close:
            return 1, "RSI_REVERSAL_LONG"
        if rsi_value >= rsi_overbought and close < open_price and close < previous_close:
            return -1, "RSI_REVERSAL_SHORT"
    if strategy_mode == "range_strict" and regime == "RANGE":
        # Extreme VWAP dislocation plus a confirmed reversal candle.
        # Unlike the legacy range rule, taker flow alone cannot trigger entry.
        if atr is not None and atr > 0 and open_price is not None and previous_close is not None:
            deviation = (range_deviation_atr if range_deviation_atr is not None else 1.0) * atr
            if (close < vwap - deviation and close > open_price
                    and close > previous_close
                    and (taker_delta is None or taker_delta >= 0.0)):
                return 1, "RANGE_STRICT_LONG"
            if (close > vwap + deviation and close < open_price
                    and close < previous_close
                    and (taker_delta is None or taker_delta <= 0.0)):
                return -1, "RANGE_STRICT_SHORT"
    if strategy_mode in ("ensemble", "breakout") and regime not in ("HIGH_VOLATILITY", "UNKNOWN"):
        if breakout_high is not None and close > breakout_high and (volume_ratio or 0) >= 1.20:
            return 1, "BREAKOUT_VOLUME_LONG"
        if breakout_low is not None and close < breakout_low and (volume_ratio or 0) >= 1.20:
            return -1, "BREAKOUT_VOLUME_SHORT"
    return 0, "NO_TRADE_REGIME_FILTER"


def attribution(trades, key, labels):
    report = {}
    for label in labels:
        selected = [x["net"] for x in trades if x.get(key) == label]
        wins = [x for x in selected if x > 0]
        losses = [x for x in selected if x < 0]
        report[label] = {
            "trades": len(selected),
            "win_rate_pct": round(100 * len(wins) / len(selected), 2) if selected else 0.0,
            "net_return_pct_compounded": round((math.prod(1 + x for x in selected) - 1) * 100, 4) if selected else 0.0,
            "profit_factor": round(sum(wins) / abs(sum(losses)), 4) if losses else (999.0 if wins else 0.0)
        }
    return report


def cost_fraction(params, bars_held=1):
    """Round-trip taker fees, spread, slippage, funding and delay penalty."""
    fee = 2*params["fee_bps"]/10000
    spread = params["spread_bps"]/10000
    slip = 2*params["slippage_bps"]/10000
    funding = abs(params["funding_bps_per_8h"])*max(0,bars_held)*params["bar_minutes"]/480/10000
    delay = params["delay_bps"]/10000
    return fee+spread+slip+funding+delay


def risk_controls(equity, peak, consecutive_losses, daily_loss_pct, params):
    """Return a sizing multiplier or hard stop; never increases above base risk."""
    if equity <= 0 or peak <= 0:
        return {"allowed":False,"risk_multiplier":0.0,"reason":"invalid equity"}
    if daily_loss_pct >= params["daily_loss_limit_pct"]:
        return {"allowed":False,"risk_multiplier":0.0,"reason":"daily loss limit"}
    if consecutive_losses >= params["max_consecutive_losses"]:
        return {"allowed":False,"risk_multiplier":0.0,"reason":"consecutive-loss lockout"}
    dd = max(0.0,(peak-equity)/peak)
    multiplier = 0.5 if dd >= params["drawdown_reduce_pct"]/100 else 1.0
    return {"allowed":True,"risk_multiplier":multiplier,"reason":"reduced risk during drawdown" if multiplier < 1 else "normal risk"}


def stop_fill_price(row, side, stop):
    """Conservative stop fill: a gap through the stop fills at the worse open."""
    if side == 1:
        if float(row["open"]) <= stop:
            return float(row["open"])
        if float(row["low"]) <= stop:
            return float(stop)
    else:
        if float(row["open"]) >= stop:
            return float(row["open"])
        if float(row["high"]) >= stop:
            return float(stop)
    return None


def _simulate(rows, start, end, params):
    # Features at index i use only candles through i. No holdout retuning.
    f = build_features(rows[:end], params.get("regime_mode", "baseline"))
    equity = peak = 1.0
    max_dd = 0.0
    trades, position = [], None
    # Consecutive-loss protection is a daily circuit breaker, not a
    # permanent lock for the remainder of a multi-year validation fold.
    consecutive_losses_today = 0
    current_day = None
    day_start_equity = equity
    regime_counts = {k: 0 for k in ("TRENDING_UP","TRENDING_DOWN","RANGE","HIGH_VOLATILITY","UNKNOWN")}
    signal_counts = {k: 0 for k in ("TREND_VWAP_LONG","TREND_VWAP_SHORT","RANGE_FLOW_LONG","RANGE_FLOW_SHORT","RANGE_PRICE_LONG","RANGE_PRICE_SHORT","RANGE_STRICT_LONG","RANGE_STRICT_SHORT","RSI_REVERSAL_LONG","RSI_REVERSAL_SHORT","BREAKOUT_VOLUME_LONG","BREAKOUT_VOLUME_SHORT")}
    taker_flow_bars = 0
    no_signal_bars = 0

    for i in range(max(start,60),end-1):
        row = rows[i]
        closed_this_bar = False
        day = int(row["time"]) // 86400000
        if day != current_day:
            current_day = day
            day_start_equity = equity
            consecutive_losses_today = 0
        daily_loss_pct = max(0.0,(day_start_equity-equity)/day_start_equity*100) if day_start_equity else 100.0
        controls = risk_controls(equity,peak,consecutive_losses_today,daily_loss_pct,params)
        reg = f["regime"][i]
        regime_counts[reg] = regime_counts.get(reg, 0) + 1
        if f["taker_delta"][i] is not None:
            taker_flow_bars += 1
        side, strategy = select_strategy(reg, f["fast"][i], f["slow"][i],
            row["close"], f["vwap"][i], f["taker_delta"][i],
            atr=f["atr"][i], open_price=row["open"],
            previous_close=rows[i-1]["close"] if i > 0 else None,
            strategy_mode=params.get("strategy_mode", "ensemble"),
            breakout_high=f["channel_high"][i], breakout_low=f["channel_low"][i],
            volume_ratio=f["volume_ratio"][i],
            htf_4h=f["htf_4h"][i], htf_1d=f["htf_1d"][i],
            range_deviation_atr=params.get("range_deviation_atr"),
            rsi_value=f["rsi"][i],
            rsi_oversold=params.get("rsi_oversold",25.0),
            rsi_overbought=params.get("rsi_overbought",75.0))
        if side:
            signal_counts[strategy] = signal_counts.get(strategy, 0) + 1
        else:
            no_signal_bars += 1

        if position:
            held = i-position["index"]
            px = float(row["close"])
            prior_atr = f["atr"][i-1] if i > 0 else None
            if position["side"] == 1:
                trail = position["best"]-prior_atr*params["trail_atr"] if prior_atr else position["stop"]
                stop = max(position["stop"],trail)
                stop_price = stop_fill_price(row,1,stop)
                target_hit = (not position["partial_done"]) and float(row["high"]) >= position["target"]
            else:
                trail = position["best"]+prior_atr*params["trail_atr"] if prior_atr else position["stop"]
                stop = min(position["stop"],trail)
                stop_price = stop_fill_price(row,-1,stop)
                target_hit = (not position["partial_done"]) and float(row["low"]) <= position["target"]

            # If stop and target both trade in one candle, stop wins (conservative).
            if stop_price is not None:
                raw = position["partial_raw"] + position["remaining"]*position["side"]*(stop_price/position["entry"]-1)
                net = (raw-cost_fraction(params,held))*position["risk_multiplier"]
                trades.append({"net":net,"regime":position["regime"],"side":position["side"],
                               "strategy":position["strategy"],"bars":held,
                               "partial_target_taken":position["partial_done"]})
                equity *= max(0.000001,1+net)
                consecutive_losses_today = consecutive_losses_today + 1 if net < 0 else 0
                position = None
                closed_this_bar = True
            elif target_hit:
                # Take half off at the target; protect the runner at break-even.
                position["partial_raw"] += 0.5*position["side"]*(position["target"]/position["entry"]-1)
                position["remaining"] = 0.5
                position["partial_done"] = True
                position["stop"] = max(position["stop"],position["entry"]) if position["side"] == 1 else min(position["stop"],position["entry"])
                if position["side"] == 1:
                    position["best"] = max(position["best"],float(row["high"]))
                else:
                    position["best"] = min(position["best"],float(row["low"]))
            elif held >= params["max_hold_bars"] or (side and side != position["side"]):
                raw = position["partial_raw"] + position["remaining"]*position["side"]*(px/position["entry"]-1)
                net = (raw-cost_fraction(params,held))*position["risk_multiplier"]
                trades.append({"net":net,"regime":position["regime"],"side":position["side"],
                               "strategy":position["strategy"],"bars":held,
                               "partial_target_taken":position["partial_done"]})
                equity *= max(0.000001,1+net)
                consecutive_losses_today = consecutive_losses_today + 1 if net < 0 else 0
                position = None
                closed_this_bar = True
            else:
                if position["side"] == 1:
                    position["best"] = max(position["best"],float(row["high"]))
                else:
                    position["best"] = min(position["best"],float(row["low"]))

        if not position and not closed_this_bar and side and controls["allowed"] and f["atr"][i] and f["atr"][i] > 0:
            entry = float(rows[i+1]["open"])
            risk = f["atr"][i]*params["stop_atr"]
            position = {"side":side,"entry":entry,"stop":entry-side*risk,
                        "target":entry+side*risk*params["reward_risk"],
                        "best":entry,"index":i+1,"regime":reg,"strategy":strategy,
                        "risk_multiplier":controls["risk_multiplier"],
                        "partial_raw":0.0,"remaining":1.0,"partial_done":False}
        peak=max(peak,equity)
        max_dd=max(max_dd,(peak-equity)/peak if peak else 0)

    if position:
        held=end-1-position["index"]
        raw=position["partial_raw"]+position["remaining"]*position["side"]*(float(rows[end-1]["close"])/position["entry"]-1)
        net=(raw-cost_fraction(params,held))*position["risk_multiplier"]
        trades.append({"net":net,"regime":position["regime"],"side":position["side"],
                       "strategy":position["strategy"],"bars":held,
                       "partial_target_taken":position["partial_done"]})
        equity*=max(0.000001,1+net)
        peak=max(peak,equity); max_dd=max(max_dd,(peak-equity)/peak if peak else 0)
    wins=[x["net"] for x in trades if x["net"]>0]
    losses=[x["net"] for x in trades if x["net"]<0]
    pf=sum(wins)/abs(sum(losses)) if losses else (999.0 if wins else 0.0)
    by_regime=attribution(trades,"regime",("TRENDING_UP","TRENDING_DOWN","RANGE","HIGH_VOLATILITY","UNKNOWN"))
    by_direction=attribution(trades,"side",(1,-1))
    by_strategy=attribution(trades,"strategy",("TREND_VWAP_LONG","TREND_VWAP_SHORT","RANGE_FLOW_LONG","RANGE_FLOW_SHORT","RANGE_PRICE_LONG","RANGE_PRICE_SHORT","RANGE_STRICT_LONG","RANGE_STRICT_SHORT","RSI_REVERSAL_LONG","RSI_REVERSAL_SHORT","BREAKOUT_VOLUME_LONG","BREAKOUT_VOLUME_SHORT"))
    return {"trades":len(trades),"net_return_pct":round((equity-1)*100,4),
            "profit_factor":round(pf,4),"max_drawdown_pct":round(max_dd*100,4),
            "by_regime":by_regime,"by_direction":{"LONG":by_direction[1],"SHORT":by_direction[-1]},
            "by_strategy":by_strategy,"long_trades":sum(x["side"]==1 for x in trades),
            "short_trades":sum(x["side"]==-1 for x in trades),
            "diagnostics":{"regime_bars":regime_counts,"signal_bars":signal_counts,
                           "no_signal_bars":no_signal_bars,"taker_flow_available_bars":taker_flow_bars,
                           "partial_target_trades":sum(x["partial_target_taken"] for x in trades)}}


def research(rows, params=None):
    rows=validate(rows)
    params=params or {"fee_bps":5.0,"spread_bps":1.0,"slippage_bps":2.0,
        "funding_bps_per_8h":1.0,"delay_bps":0.5,"bar_minutes":15,
        "stop_atr":1.5,"trail_atr":2.0,"reward_risk":1.8,"max_hold_bars":24,
        "daily_loss_limit_pct":3.0,"max_consecutive_losses":4,"drawdown_reduce_pct":8.0}
    # Three chronological folds. Purge/embargo equals max holding horizon at each boundary.
    n=len(rows); embargo=int(params["max_hold_bars"])
    bounds=[(int(n*.50),int(n*.67)),(int(n*.67),int(n*.83)),(int(n*.83),n)]
    folds=[]
    for number,(a,b) in enumerate(bounds,1):
        test_start=a+embargo
        if b-test_start < 50: continue
        result=_simulate(rows,test_start,b,params)
        passed=(result["trades"]>=30 and result["net_return_pct"]>0 and
                result["profit_factor"]>1.2 and result["max_drawdown_pct"]<15)
        folds.append({"fold":number,"purge_embargo_bars":embargo,"test_start_index":test_start,
                      "test_end_index_exclusive":b,"result":result,"fold_gate":"PASS" if passed else "FAIL"})
    # Fixed-parameter alternative classifier comparison on identical chronological
    # folds. This is a pre-registered experiment, not a search over holdout data.
    adaptive_params = {**params, "regime_mode": "adaptive"}
    adaptive_folds = []
    for number,(a,b) in enumerate(bounds,1):
        test_start=a+embargo
        if b-test_start < 50:
            continue
        result=_simulate(rows,test_start,b,adaptive_params)
        passed=(result["trades"]>=30 and result["net_return_pct"]>0 and
                result["profit_factor"]>1.2 and result["max_drawdown_pct"]<15)
        adaptive_folds.append({"fold":number,"result":result,
                               "fold_gate":"PASS" if passed else "FAIL"})
    adaptive_pass=(len(adaptive_folds)==3 and all(x["fold_gate"]=="PASS" for x in adaptive_folds))
    pass_gate=(len(folds)==3 and all(x["fold_gate"]=="PASS" for x in folds))

    # Choose a strategy family on the first 50% training segment only.
    training_end = int(n * 0.50)
    strategy_candidates = []
    candidate_configs = [
        {"strategy": mode, "strategy_mode": mode}
        for mode in ("trend", "mean_reversion", "breakout", "htf_trend")
    ] + [
        {"strategy": f"range_strict_{threshold:.2f}atr",
         "strategy_mode": "range_strict", "range_deviation_atr": threshold}
        for threshold in (0.75, 1.00, 1.25, 1.50)
    ] + [
        {"strategy": f"rsi_reversal_{low}_{high}",
         "strategy_mode": "rsi_reversal", "rsi_oversold": low, "rsi_overbought": high}
        for low, high in ((20,80),(25,75),(30,70))
    ]
    # Seven-part upgrade: compare a small, pre-registered exit-profile set
    # on training data only. Each symbol runs its own selection; no shared
    # coin parameters and no OOS/holdout tuning.
    exit_profiles = [
        {"exit_profile":"baseline","stop_atr":params["stop_atr"],"trail_atr":params["trail_atr"],
         "reward_risk":params["reward_risk"],"max_hold_bars":params["max_hold_bars"]},
        {"exit_profile":"tight_risk","stop_atr":1.25,"trail_atr":1.50,"reward_risk":1.50,"max_hold_bars":16},
        {"exit_profile":"balanced_runner","stop_atr":1.50,"trail_atr":2.00,"reward_risk":2.10,"max_hold_bars":24},
        {"exit_profile":"wide_trend","stop_atr":1.75,"trail_atr":2.50,"reward_risk":2.10,"max_hold_bars":32},
    ]
    expanded_candidates = []
    for candidate in candidate_configs:
        for regime_mode in ("baseline", "adaptive"):
            for profile in exit_profiles:
                expanded_candidates.append({**candidate, **profile,
                    "regime_mode":regime_mode,
                    "strategy": f'{candidate["strategy"]}__{regime_mode}__{profile["exit_profile"]}'})
    for candidate in expanded_candidates:
        candidate_params = {**params, **candidate}
        train = _simulate(rows, 60, training_end, candidate_params)
        # Training is used only to rank candidates, not to demand a profitable
        # result before an untouched OOS evaluation. The strict profitability
        # gate remains unchanged on every OOS fold.
        eligible = train["trades"] >= 30
        strategy_candidates.append({"strategy": candidate["strategy"], "strategy_mode": candidate["strategy_mode"],
                                    "training": train, "eligible_for_oos": eligible,
                                    "range_deviation_atr": candidate.get("range_deviation_atr"),
                                    "rsi_oversold": candidate.get("rsi_oversold"),
                                    "rsi_overbought": candidate.get("rsi_overbought"),
                                    "exit_profile": candidate["exit_profile"],
                                    "stop_atr": candidate["stop_atr"],
                                    "trail_atr": candidate["trail_atr"],
                                    "reward_risk": candidate["reward_risk"],
                                    "max_hold_bars": candidate["max_hold_bars"],
                                    "regime_mode":candidate["regime_mode"]})
    eligible_candidates = [x for x in strategy_candidates if x["eligible_for_oos"]]
    selected_strategy = (max(eligible_candidates,
        key=lambda x: (x["training"]["profit_factor"],
                       x["training"]["net_return_pct"],
                       -x["training"]["max_drawdown_pct"]))["strategy"]
        if eligible_candidates else None)
    selected_strategy_folds = []
    if selected_strategy is not None:
        selected_candidate = next(x for x in eligible_candidates if x["strategy"] == selected_strategy)
        selected_mode = selected_candidate["strategy_mode"] if "strategy_mode" in selected_candidate else selected_strategy
        selected_params = {**params, "strategy_mode": selected_mode,
                           "stop_atr": selected_candidate["stop_atr"],
                           "trail_atr": selected_candidate["trail_atr"],
                           "reward_risk": selected_candidate["reward_risk"],
                           "max_hold_bars": selected_candidate["max_hold_bars"],
                           "regime_mode":selected_candidate["regime_mode"]}
        if selected_candidate.get("range_deviation_atr") is not None:
            selected_params["range_deviation_atr"] = selected_candidate["range_deviation_atr"]
        for key in ("rsi_oversold", "rsi_overbought"):
            if selected_candidate.get(key) is not None:
                selected_params[key] = selected_candidate[key]
        for number, (a, b) in enumerate(bounds, 1):
            test_start = a + embargo
            if b - test_start < 50:
                continue
            result = _simulate(rows, test_start, b, selected_params)
            passed = (result["trades"] >= 30 and result["net_return_pct"] > 0
                      and result["profit_factor"] > 1.2
                      and result["max_drawdown_pct"] < 15)
            selected_strategy_folds.append({"fold": number, "result": result,
                                            "fold_gate": "PASS" if passed else "FAIL"})
    selected_strategy_pass = (selected_strategy is not None
        and len(selected_strategy_folds) == 3
        and all(x["fold_gate"] == "PASS" for x in selected_strategy_folds))
    return {"generated_at":datetime.now(timezone.utc).isoformat(),
        "engine":"Seven-Layer Adaptive Profitability Research Engine",
        "data_timeframe":"15m",
        "status":"PASS_RESEARCH_GATE" if selected_strategy_pass else "FAIL_RESEARCH_GATE",
        "authorization":"RESEARCH_ONLY_NOT_A_LIVE_SIGNAL",
        "upgrades":{
          "1_regime_detection":"Causal trend-up/trend-down/range/high-volatility classification",
          "2_entry_engine":"EMA/VWAP trend continuation; range uses taker-flow fade when verified, otherwise VWAP-deviation plus bullish/bearish candle reversal; high-volatility and unknown regimes abstain",
          "2b_higher_timeframe_experiment":"Optional htf_trend candidate requires completed UTC 4H and 1D EMA20/EMA50 biases to agree with the 15m trend; partial HTF candles are never used.",
          "2c_strict_range_experiment":"New range_strict candidates require a configurable 0.75-1.50 ATR VWAP dislocation plus a reversal candle; taker-flow alone cannot trigger an entry. Threshold is selected on the first 50% training segment only.",
          "2d_rsi_reversal_experiment":"Causal Wilder RSI(14) extreme-zone reversal candidates (20/80, 25/75, 30/70) require a confirmed two-candle reversal; thresholds are selected on training data only.",
          "3_exit_engine":"ATR initial stop, prior-bar ATR trailing stop, partial target, time exit and reversal exit; conservative intrabar ordering",
          "4_execution_costs":"Round-trip fees, spread, slippage, funding accrual and delay penalty",
          "5_optimizer":"Pre-registered configuration with separate LONG/SHORT, regime and strategy attribution; no holdout retuning",
          "6_validation":"Three chronological unseen folds with max-hold purge/embargo",
          "7_risk_engine":"Daily loss lockout, consecutive-loss lockout and drawdown risk reduction"},
        "cost_assumptions":{k:params[k] for k in ("fee_bps","spread_bps","slippage_bps","funding_bps_per_8h","delay_bps","bar_minutes")},
        "baseline_folds":folds,
        "folds":(selected_strategy_folds if selected_strategy is not None else folds),
        "strategy_selection_experiment":{
          "selection_data":"First 50% chronological training segment only; candidates need at least 30 training trades and are ranked by training profit factor, net return and drawdown. Positive training return is not a precondition; later folds are untouched OOS tests and retain the strict profitability gate.",
          "candidates":strategy_candidates,
          "selected_strategy":selected_strategy,
          "selected_strategy_mode": (selected_candidate.get("strategy_mode") if selected_strategy is not None else None),
          "selected_exit_profile": (selected_candidate.get("exit_profile") if selected_strategy is not None else None),
          "selected_regime_mode": (selected_candidate.get("regime_mode") if selected_strategy is not None else None),
          "selected_parameters": ({k:selected_candidate[k] for k in ("stop_atr","trail_atr","reward_risk","max_hold_bars")} if selected_strategy is not None else None),
          "out_of_sample_folds":selected_strategy_folds,
          "strict_all_folds_pass":selected_strategy_pass,
          "policy":"Each coin independently ranks trend, mean-reversion, breakout, HTF trend, strict-range and RSI-reversal strategy candidates crossed with baseline/adaptive causal regime classifiers and four pre-registered exit profiles on the first 50% training segment; the selected strategy and exit profile are evaluated on all three untouched OOS folds. Adaptive regime classification is separately compared against baseline on identical folds. Training profitability is not assumed and the unchanged strict OOS gate is never relaxed. No holdout retuning or forced PASS."
        },
        "regime_classifier_experiment":{
          "purpose":"Compare fixed baseline thresholds with a volatility-scaled causal trend threshold",
          "baseline":{"mode":"baseline","folds":[{"fold":x["fold"],"fold_gate":x["fold_gate"],"trades":x["result"]["trades"],"net_return_pct":x["result"]["net_return_pct"],"profit_factor":x["result"]["profit_factor"],"max_drawdown_pct":x["result"]["max_drawdown_pct"],"regime_bars":x["result"]["diagnostics"]["regime_bars"]} for x in folds]},
          "adaptive":{"mode":"adaptive","rule":"trend efficiency >= 0.32 and absolute move >= max(0.30%, realized_volatility * sqrt(lookback_returns) * 0.65); high-volatility cutoff unchanged at 0.30% per bar","folds":[{"fold":x["fold"],"fold_gate":x["fold_gate"],"trades":x["result"]["trades"],"net_return_pct":x["result"]["net_return_pct"],"profit_factor":x["result"]["profit_factor"],"max_drawdown_pct":x["result"]["max_drawdown_pct"],"regime_bars":x["result"]["diagnostics"]["regime_bars"]} for x in adaptive_folds],
                       "strict_all_folds_pass":adaptive_pass},
          "selection_policy":"No holdout retuning; baseline remains the primary report. Adaptive is experimental and cannot authorize signals unless it independently passes the unchanged gate."
        },
        "validation_design":"Three chronological unseen test folds; max-hold purge/embargo; fixed pre-registered parameters; no tuning on test folds",
        "risk_policy":{"daily_loss_limit_pct":params["daily_loss_limit_pct"],
                       "max_consecutive_losses":params["max_consecutive_losses"],
                       "drawdown_reduce_pct":params["drawdown_reduce_pct"],
                       "note":"Risk controls are policy outputs; no orders or account balances are accessed."},
        "gate":{"minimum_trades_per_fold":30,"profit_factor_strictly_above":1.2,
                "net_return_strictly_positive":True,"max_drawdown_strictly_below_pct":15,
                "all_three_folds_must_pass":True},
        "warning":"Research only. A PASS is historical evidence, not a guarantee or authorization for live trading."}


def main():
    market=json.loads(Path("market_data.json").read_text(encoding="utf-8"))
    frame=market.get("timeframes",{}).get("15m",{})
    if frame.get("ok") is not True:
        raise SystemExit("Closed 15m USD-M Futures data unavailable; no profitability report generated.")
    report=research(frame.get("candles",[]))
    Path("profitability_upgrade_report.json").write_text(json.dumps(report,indent=2),encoding="utf-8")
    print(json.dumps({"status":report["status"],"folds":[x["fold_gate"] for x in report["folds"]]},indent=2))


if __name__=="__main__":
    main()
