#!/usr/bin/env python3
"""Cost-aware walk-forward BTC strategy research. Research only; never places orders."""
import argparse
import itertools
import json
import math
from pathlib import Path


def ema(values, period):
    if period < 2:
        raise ValueError("EMA period must be >= 2")
    alpha = 2.0 / (period + 1.0)
    out = [float(values[0])]
    for value in values[1:]:
        out.append(alpha * float(value) + (1.0 - alpha) * out[-1])
    return out


def rsi(values, period=14):
    if len(values) <= period:
        return [50.0] * len(values)
    changes = [float(b) - float(a) for a, b in zip(values[:-1], values[1:])]
    gain = sum(max(x, 0.0) for x in changes[:period]) / period
    loss = sum(max(-x, 0.0) for x in changes[:period]) / period
    out = [50.0] * period
    def value(g, l):
        return 100.0 if l == 0 and g > 0 else (50.0 if l == 0 else 100.0 - 100.0 / (1.0 + g / l))
    out.append(value(gain, loss))
    for change in changes[period:]:
        gain = (gain * (period - 1) + max(change, 0.0)) / period
        loss = (loss * (period - 1) + max(-change, 0.0)) / period
        out.append(value(gain, loss))
    return out[:len(values)]


def atr_series(candles, period=14):
    out = [None] * len(candles)
    trs = []
    for i, row in enumerate(candles):
        if i == 0:
            trs.append(float(row["high"]) - float(row["low"]))
        else:
            prev = float(candles[i - 1]["close"])
            trs.append(max(float(row["high"]) - float(row["low"]),
                           abs(float(row["high"]) - prev), abs(float(row["low"]) - prev)))
        if i >= period - 1:
            out[i] = sum(trs[i - period + 1:i + 1]) / period
    return out



def adx_series(candles, period=14):
    """Wilder ADX; each value uses only candles up to that index."""
    n = len(candles)
    out = [None] * n
    if n < period * 2:
        return out
    tr, plus_dm, minus_dm = [], [], []
    for i, row in enumerate(candles):
        if i == 0:
            tr.append(row["high"] - row["low"])
            plus_dm.append(0.0)
            minus_dm.append(0.0)
            continue
        prev = candles[i - 1]
        up = row["high"] - prev["high"]
        down = prev["low"] - row["low"]
        tr.append(max(row["high"] - row["low"],
                      abs(row["high"] - prev["close"]),
                      abs(row["low"] - prev["close"])))
        plus_dm.append(up if up > down and up > 0 else 0.0)
        minus_dm.append(down if down > up and down > 0 else 0.0)
    sm_tr = sum(tr[1:period + 1])
    sm_plus = sum(plus_dm[1:period + 1])
    sm_minus = sum(minus_dm[1:period + 1])
    dx = [None] * n
    for i in range(period, n):
        if i > period:
            sm_tr = sm_tr - sm_tr / period + tr[i]
            sm_plus = sm_plus - sm_plus / period + plus_dm[i]
            sm_minus = sm_minus - sm_minus / period + minus_dm[i]
        pdi = 100.0 * sm_plus / sm_tr if sm_tr else 0.0
        mdi = 100.0 * sm_minus / sm_tr if sm_tr else 0.0
        denom = pdi + mdi
        dx[i] = 100.0 * abs(pdi - mdi) / denom if denom else 0.0
    first = period * 2 - 1
    if first < n and all(x is not None for x in dx[period:first + 1]):
        out[first] = sum(dx[period:first + 1]) / period
        for i in range(first + 1, n):
            out[i] = ((out[i - 1] * (period - 1)) + dx[i]) / period
    return out

def validate_candles(candles):
    if not isinstance(candles, list) or len(candles) < 500:
        raise ValueError("At least 500 closed candles are required for three walk-forward folds")
    previous, clean = None, []
    for row in candles:
        c = {k: float(row[k]) for k in ("open", "high", "low", "close", "volume")}
        if not all(math.isfinite(v) for v in c.values()):
            raise ValueError("Candle contains non-finite values")
        if min(c["open"], c["high"], c["low"], c["close"]) <= 0 or c["volume"] < 0:
            raise ValueError("Invalid OHLCV values")
        if c["high"] < max(c["open"], c["close"], c["low"]) or c["low"] > min(c["open"], c["close"]):
            raise ValueError("Invalid candle high/low")
        stamp = int(row["time"])
        if previous is not None and stamp <= previous:
            raise ValueError("Candle timestamps must be strictly increasing")
        previous = stamp
        clean.append({**c, "time": stamp})
    return clean


def entry_setup(candles, i, fast, slow, momentum, atrs, params, adx_values=None):
    """Return (side, regime, reason) using only the current and prior closed bars."""
    if i < max(params["slow"], 25) or atrs[i] is None or atrs[i] <= 0:
        return 0, "WARMUP", "insufficient indicator history"
    row = candles[i]
    close, high, low = row["close"], row["high"], row["low"]
    a = atrs[i]
    spread = abs(fast[i] - slow[i]) / a
    trend = spread >= params["trend_atr_spread"]
    prior = candles[i - 20:i]
    prior_high = max(x["high"] for x in prior)
    prior_low = min(x["low"] for x in prior)
    avg_volume = sum(x["volume"] for x in prior[-14:]) / 14.0
    volume_ok = avg_volume <= 0 or row["volume"] >= avg_volume * params["volume_multiple"]
    bullish_sweep = low < prior_low and close > prior_low and volume_ok
    bearish_sweep = high > prior_high and close < prior_high and volume_ok
    adx = adx_values[i] if adx_values is not None else None
    if trend:
        if adx is not None and adx < params.get("min_adx", 18):
            return 0, "TREND", "trend strength below ADX threshold"
        if fast[i] > slow[i] and close > fast[i] and 50 <= momentum[i] <= params["trend_rsi_long"]:
            return 1, "TREND", "EMA trend + RSI momentum"
        if fast[i] < slow[i] and close < fast[i] and params["trend_rsi_short"] <= momentum[i] <= 50:
            return -1, "TREND", "EMA trend + RSI momentum"
    else:
        # Do not fade a range sweep while ADX still signals a strong directional move.
        if adx is not None and adx > params.get("range_adx_max", 22):
            return 0, "RANGE", "range setup blocked by elevated ADX"
        # Range regime: fade only an extended move that also sweeps and reclaims liquidity.
        if bullish_sweep and momentum[i] <= params["range_rsi_low"]:
            return 1, "RANGE", "bullish liquidity sweep + reclaim + volume"
        if bearish_sweep and momentum[i] >= params["range_rsi_high"]:
            return -1, "RANGE", "bearish liquidity sweep + reclaim + volume"
    return 0, "TREND" if trend else "RANGE", "no confirmed setup"


def simulate(candles, params, fee_bps=5.0, slippage_bps=2.0, score_start=0):
    """One position at a time; next-open entry, ATR stop/target, conservative stop-first fills."""
    closes = [c["close"] for c in candles]
    fast, slow = ema(closes, params["fast"]), ema(closes, params["slow"])
    momentum, atrs = rsi(closes, params["rsi_period"]), atr_series(candles, params["atr_period"])
    adx_values = adx_series(candles, params.get("adx_period", 14))
    cost = (fee_bps + slippage_bps) / 10000.0
    equity, peak, max_dd = 1.0, 1.0, 0.0
    trades, position, regimes = [], None, {"TREND": 0, "RANGE": 0}
    for i in range(max(score_start, 1), len(candles) - 1):
        row = candles[i]
        if position:
            side = position["side"]
            # Mark open risk every bar; closed-trade-only drawdown materially
            # understates risk during adverse excursions before a stop is hit.
            unrealized = side * (row["close"] / position["entry"] - 1.0) - cost
            marked_equity = equity * max(0.0, 1.0 + unrealized)
            peak = max(peak, marked_equity)
            if peak:
                max_dd = max(max_dd, (peak - marked_equity) / peak)

            # Model stop gaps at the worse opening price. Profit targets remain
            # conservative limit fills at the target, even when price gaps past.
            stop_gap = (row["open"] <= position["stop"]) if side == 1 else (row["open"] >= position["stop"])
            target_gap = (row["open"] >= position["target"]) if side == 1 else (row["open"] <= position["target"])
            stop_hit = row["low"] <= position["stop"] if side == 1 else row["high"] >= position["stop"]
            target_hit = row["high"] >= position["target"] if side == 1 else row["low"] <= position["target"]
            exit_price = None
            if stop_gap:
                exit_price = row["open"]  # adverse gap-through-stop slippage
            elif stop_hit:  # conservative if stop and target both trade within one candle
                exit_price = position["stop"]
            elif target_gap or target_hit:
                exit_price = position["target"]
            elif i - position["entry_index"] >= params["max_hold_bars"]:
                exit_price = row["close"]
            if exit_price is not None:
                fill = exit_price * (1.0 - side * cost)
                net = side * (fill / position["entry"] - 1.0)
                trades.append(net)
                equity *= max(0.0, 1.0 + net)
                position = None
        if not position:
            side, regime, _ = entry_setup(candles, i, fast, slow, momentum, atrs, params, adx_values)
            if side:
                next_open = candles[i + 1]["open"]
                entry = next_open * (1.0 + side * cost)
                risk = atrs[i] * params["stop_atr"]
                position = {"side": side, "entry": entry,
                            "stop": next_open - side * risk,
                            "target": next_open + side * risk * params["reward_risk"],
                            "entry_index": i + 1}
                regimes[regime] += 1
        peak = max(peak, equity)
        if peak:
            max_dd = max(max_dd, (peak - equity) / peak)
    if position:
        last = candles[-1]["close"] * (1.0 - position["side"] * cost)
        net = position["side"] * (last / position["entry"] - 1.0)
        trades.append(net)
        equity *= max(0.0, 1.0 + net)
        peak = max(peak, equity)
        if peak:
            max_dd = max(max_dd, (peak - equity) / peak)
    wins = sum(x > 0 for x in trades)
    gross_win, gross_loss = sum(x for x in trades if x > 0), abs(sum(x for x in trades if x < 0))
    return {
        "trades": len(trades), "win_rate_pct": round(100 * wins / len(trades), 2) if trades else 0.0,
        "net_return_pct": round((equity - 1.0) * 100, 4),
        "max_drawdown_pct": round(max_dd * 100, 4),
        "profit_factor": round(gross_win / gross_loss, 4) if gross_loss else (999.0 if gross_win else 0.0),
        "trend_entries": regimes["TREND"], "range_sweep_entries": regimes["RANGE"]
    }


def parameter_grid():
    for fast, slow, spread, stop, rr, vol, min_adx in itertools.product(
        (8, 12, 18), (40, 60, 80), (0.25, 0.45), (1.25, 1.75), (1.5, 2.0), (1.0, 1.2), (15, 20, 25)
    ):
        if fast < slow:
            yield {"fast": fast, "slow": slow, "rsi_period": 14, "atr_period": 14, "adx_period": 14,\n                   "min_adx": min_adx, "range_adx_max": 22,
                   "trend_atr_spread": spread, "trend_rsi_long": 68, "trend_rsi_short": 32,
                   "range_rsi_low": 35, "range_rsi_high": 65, "volume_multiple": vol,
                   "stop_atr": stop, "reward_risk": rr, "max_hold_bars": 24}


def walk_forward(candles, fee_bps=5.0, slippage_bps=2.0):
    if fee_bps < 0 or slippage_bps < 0:
        raise ValueError("Fees and slippage must be non-negative")
    candles = validate_candles(candles)
    n = len(candles)
    boundaries = [(0, int(n * .50), int(n * .67)),
                  (0, int(n * .67), int(n * .83)), (0, int(n * .83), n)]
    folds = []
    for fold_no, (train_start, train_end, test_end) in enumerate(boundaries, 1):
        train, test = candles[train_start:train_end], candles[train_end:test_end]
        if len(train) < 250 or len(test) < 50:
            continue
        candidates = []
        for params in parameter_grid():
            result = simulate(train, params, fee_bps, slippage_bps, score_start=200)
            if result["trades"] >= 5:
                objective = (result["net_return_pct"] - 0.75 * result["max_drawdown_pct"]
                             + min(result["profit_factor"], 3.0) * 0.5)
                candidates.append((objective, params, result))
        if not candidates:
            folds.append({"fold": fold_no, "status": "INSUFFICIENT_TRAINING_TRADES"})
            continue
        _, best_params, train_result = max(candidates, key=lambda x: x[0])
        test_result = simulate(train[-200:] + test, best_params, fee_bps, slippage_bps, score_start=200)
        folds.append({"fold": fold_no, "status": "SCORED", "parameters": best_params,
                      "training": train_result, "unseen_test": test_result})
    scored = [f for f in folds if f.get("status") == "SCORED"]
    positive = [f for f in scored if f["unseen_test"]["net_return_pct"] > 0
                and f["unseen_test"]["trades"] >= 3 and f["unseen_test"]["profit_factor"] > 1]
    gate = (len(scored) == 3 and len(positive) >= 2
            and sum(f["unseen_test"]["net_return_pct"] for f in scored) > 0
            and max(f["unseen_test"]["max_drawdown_pct"] for f in scored) <= 15)
    return {
        "engine": "BTC Regime + Liquidity Sweep + ATR Walk-Forward Optimizer",
        "status": "PASS_RESEARCH_GATE" if gate else "FAIL_RESEARCH_GATE",
        "authorization": "RESEARCH_ONLY_NOT_A_LIVE_SIGNAL",
        "data_candles": n, "fee_bps_per_side": fee_bps, "slippage_bps_per_side": slippage_bps,
        "strategy_components": ["trend/range regime separation", "Wilder ADX trend-strength and range-strength filter", "20-bar liquidity sweep and reclaim with volume confirmation",
                                "ATR stop-loss and risk/reward take-profit", "maximum holding period", "conservative stop-first intrabar assumption"],
        "folds": folds,
        "summary": {"scored_folds": len(scored), "positive_unseen_folds": len(positive),
                    "aggregate_unseen_return_pct": round(sum(f["unseen_test"]["net_return_pct"] for f in scored), 4)},
        "risk_model_notes": ["Open positions are marked to market each candle for drawdown measurement.", "Stop gaps fill at the adverse candle open; same-candle stop/target ambiguity is resolved stop-first.", "Profit targets use conservative target-price fills; fees and slippage apply on both sides."],
        "warning": "Historical walk-forward results do not guarantee future profit. This module does not authorize LONG/SHORT signals or place orders."
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("candles", help="JSON file containing chronological closed OHLCV candles")
    parser.add_argument("--fee-bps", type=float, default=5.0)
    parser.add_argument("--slippage-bps", type=float, default=2.0)
    parser.add_argument("--output", default="walk_forward_report.json")
    args = parser.parse_args()
    if args.fee_bps < 0 or args.slippage_bps < 0:
        parser.error("fees and slippage must be non-negative")
    data = json.loads(Path(args.candles).read_text(encoding="utf-8"))
    report = walk_forward(data, args.fee_bps, args.slippage_bps)
    Path(args.output).write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps({"status": report["status"], "summary": report["summary"]}, indent=2))


if __name__ == "__main__":
    main()
