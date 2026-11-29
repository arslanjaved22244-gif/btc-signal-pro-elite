#!/usr/bin/env python3
"""Cost-aware, robustness-first walk-forward BTC research. Research only; never places orders."""
import argparse
import itertools
import json
import math
import statistics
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
    """Wilder-smoothed ADX; unavailable until the full 2*period warm-up completes."""
    size = len(candles)
    out = [None] * size
    if size < 2 * period:
        return out
    tr, plus_dm, minus_dm = [0.0] * size, [0.0] * size, [0.0] * size
    for i in range(1, size):
        current, previous = candles[i], candles[i - 1]
        up = float(current["high"]) - float(previous["high"])
        down = float(previous["low"]) - float(current["low"])
        plus_dm[i] = up if up > down and up > 0 else 0.0
        minus_dm[i] = down if down > up and down > 0 else 0.0
        tr[i] = max(float(current["high"]) - float(current["low"]),
                    abs(float(current["high"]) - float(previous["close"])),
                    abs(float(current["low"]) - float(previous["close"])))
    smooth_tr = sum(tr[1:period + 1])
    smooth_plus = sum(plus_dm[1:period + 1])
    smooth_minus = sum(minus_dm[1:period + 1])
    dx_values = [None] * size
    for i in range(period, size):
        if i > period:
            smooth_tr = smooth_tr - smooth_tr / period + tr[i]
            smooth_plus = smooth_plus - smooth_plus / period + plus_dm[i]
            smooth_minus = smooth_minus - smooth_minus / period + minus_dm[i]
        if smooth_tr <= 0:
            dx_values[i] = 0.0
        else:
            plus_di = 100.0 * smooth_plus / smooth_tr
            minus_di = 100.0 * smooth_minus / smooth_tr
            denom = plus_di + minus_di
            dx_values[i] = 0.0 if denom <= 0 else 100.0 * abs(plus_di - minus_di) / denom
    first_adx_index = 2 * period - 1
    initial = [x for x in dx_values[period:first_adx_index + 1] if x is not None]
    if len(initial) < period:
        return out
    current_adx = sum(initial) / period
    out[first_adx_index] = current_adx
    for i in range(first_adx_index + 1, size):
        current_adx = ((current_adx * (period - 1)) + float(dx_values[i])) / period
        out[i] = current_adx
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


def entry_setup(candles, i, fast, slow, momentum, atrs, adx, params):
    """Return (side, regime, reason) using only current and prior closed bars."""
    if (i < max(params["slow"], 2 * params["adx_period"], 25)
            or atrs[i] is None or atrs[i] <= 0 or adx[i] is None):
        return 0, "WARMUP", "insufficient indicator history"
    row = candles[i]
    close, high, low = row["close"], row["high"], row["low"]
    a = atrs[i]
    spread = abs(fast[i] - slow[i]) / a
    trend = spread >= params["trend_atr_spread"] and adx[i] >= params["trend_adx_min"]
    ranging = spread < params["trend_atr_spread"] and adx[i] <= params["range_adx_max"]
    prior = candles[i - 20:i]
    prior_high = max(x["high"] for x in prior)
    prior_low = min(x["low"] for x in prior)
    avg_volume = sum(x["volume"] for x in prior[-14:]) / 14.0
    volume_ok = avg_volume <= 0 or row["volume"] >= avg_volume * params["volume_multiple"]
    bullish_sweep = low < prior_low and close > prior_low and volume_ok
    bearish_sweep = high > prior_high and close < prior_high and volume_ok
    if trend:
        if fast[i] > slow[i] and close > fast[i] and 50 <= momentum[i] <= params["trend_rsi_long"]:
            return 1, "TREND", "EMA trend + ADX strength + RSI momentum"
        if fast[i] < slow[i] and close < fast[i] and params["trend_rsi_short"] <= momentum[i] <= 50:
            return -1, "TREND", "EMA trend + ADX strength + RSI momentum"
    elif ranging:
        if bullish_sweep and momentum[i] <= params["range_rsi_low"]:
            return 1, "RANGE", "bullish liquidity sweep + reclaim + volume + low ADX"
        if bearish_sweep and momentum[i] >= params["range_rsi_high"]:
            return -1, "RANGE", "bearish liquidity sweep + reclaim + volume + low ADX"
    return 0, "TREND" if trend else ("RANGE" if ranging else "TRANSITION"), "no confirmed setup"


def simulate(candles, params, fee_bps=5.0, slippage_bps=2.0, score_start=0):
    """One position at a time; next-open entry, ATR stop/target, conservative stop-first fills."""
    closes = [c["close"] for c in candles]
    fast, slow = ema(closes, params["fast"]), ema(closes, params["slow"])
    momentum = rsi(closes, params["rsi_period"])
    atrs = atr_series(candles, params["atr_period"])
    adx = adx_series(candles, params["adx_period"])
    cost = (fee_bps + slippage_bps) / 10000.0
    equity, peak, max_dd = 1.0, 1.0, 0.0
    trades, position, regimes = [], None, {"TREND": 0, "RANGE": 0}
    for i in range(max(score_start, 1), len(candles) - 1):
        row = candles[i]
        if position:
            side = position["side"]
            unrealized = side * (row["close"] / position["entry"] - 1.0) - cost
            marked_equity = equity * max(0.0, 1.0 + unrealized)
            peak = max(peak, marked_equity)
            if peak:
                max_dd = max(max_dd, (peak - marked_equity) / peak)
            stop_gap = (row["open"] <= position["stop"]) if side == 1 else (row["open"] >= position["stop"])
            target_gap = (row["open"] >= position["target"]) if side == 1 else (row["open"] <= position["target"])
            stop_hit = row["low"] <= position["stop"] if side == 1 else row["high"] >= position["stop"]
            target_hit = row["high"] >= position["target"] if side == 1 else row["low"] <= position["target"]
            exit_price = None
            if stop_gap:
                exit_price = row["open"]
            elif stop_hit:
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
            side, regime, _ = entry_setup(candles, i, fast, slow, momentum, atrs, adx, params)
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
    gross_win = sum(x for x in trades if x > 0)
    gross_loss = abs(sum(x for x in trades if x < 0))
    return {
        "trades": len(trades),
        "win_rate_pct": round(100 * wins / len(trades), 2) if trades else 0.0,
        "net_return_pct": round((equity - 1.0) * 100, 4),
        "max_drawdown_pct": round(max_dd * 100, 4),
        "profit_factor": round(gross_win / gross_loss, 4) if gross_loss else (999.0 if gross_win else 0.0),
        "trend_entries": regimes["TREND"], "range_sweep_entries": regimes["RANGE"]
    }


def parameter_grid():
    # Deliberately smaller search space to reduce parameter mining / overfit risk.
    for fast, slow, spread, stop, rr, vol, trend_adx, range_adx in itertools.product(
        (8, 12), (40, 60), (0.30, 0.50), (1.5, 2.0), (1.5, 2.0),
        (1.0, 1.2), (18.0, 22.0), (16.0, 20.0)
    ):
        if fast < slow and range_adx < trend_adx:
            yield {
                "fast": fast, "slow": slow, "rsi_period": 14, "atr_period": 14,
                "adx_period": 14, "trend_atr_spread": spread,
                "trend_adx_min": trend_adx, "range_adx_max": range_adx,
                "trend_rsi_long": 68, "trend_rsi_short": 32,
                "range_rsi_low": 35, "range_rsi_high": 65,
                "volume_multiple": vol, "stop_atr": stop,
                "reward_risk": rr, "max_hold_bars": 24
            }


def robust_training_score(train, params, fee_bps, slippage_bps):
    """Score a candidate on three chronological training subwindows, not one aggregate."""
    core_start = 200
    core_length = len(train) - core_start
    if core_length < 150:
        return None
    boundaries = [core_start + int(core_length * i / 3) for i in range(4)]
    windows = []
    for start, end in zip(boundaries[:-1], boundaries[1:]):
        context_start = max(0, start - 200)
        window = train[context_start:end]
        score_start = start - context_start
        result = simulate(window, params, fee_bps, slippage_bps, score_start=score_start)
        if result["trades"] >= 2:
            windows.append(result)
    if len(windows) < 2:
        return None
    median_return = statistics.median(x["net_return_pct"] for x in windows)
    median_drawdown = statistics.median(x["max_drawdown_pct"] for x in windows)
    median_pf = statistics.median(min(x["profit_factor"], 3.0) for x in windows)
    score = median_return - 0.75 * median_drawdown + 0.25 * median_pf
    return {"score": score, "subwindows": windows,
            "median_return_pct": round(median_return, 4),
            "median_drawdown_pct": round(median_drawdown, 4),
            "median_profit_factor": round(median_pf, 4)}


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
        if len(train) < 500 or len(test) < 50:
            continue
        candidates = []
        for params in parameter_grid():
            result = simulate(train, params, fee_bps, slippage_bps, score_start=200)
            if result["trades"] < 8:
                continue
            robust = robust_training_score(train, params, fee_bps, slippage_bps)
            if robust is not None:
                candidates.append((robust["score"], params, result, robust))
        if not candidates:
            folds.append({"fold": fold_no, "status": "INSUFFICIENT_ROBUST_TRAINING_TRADES"})
            continue
        _, best_params, train_result, robust_train = max(candidates, key=lambda x: x[0])
        test_context = train[-200:] + test
        test_result = simulate(test_context, best_params, fee_bps, slippage_bps, score_start=200)
        stress_result = simulate(test_context, best_params, fee_bps * 1.5, slippage_bps * 1.5, score_start=200)
        folds.append({
            "fold": fold_no, "status": "SCORED", "parameters": best_params,
            "training": train_result, "robust_training": robust_train,
            "unseen_test": test_result, "stressed_cost_unseen_test": stress_result
        })
    scored = [f for f in folds if f.get("status") == "SCORED"]
    positive = [f for f in scored if f["unseen_test"]["net_return_pct"] > 0
                and f["unseen_test"]["trades"] >= 5 and f["unseen_test"]["profit_factor"] > 1]
    stress_positive = [f for f in scored if f["stressed_cost_unseen_test"]["net_return_pct"] > 0
                       and f["stressed_cost_unseen_test"]["trades"] >= 5
                       and f["stressed_cost_unseen_test"]["profit_factor"] > 1]
    aggregate_return = sum(f["unseen_test"]["net_return_pct"] for f in scored)
    aggregate_stress_return = sum(f["stressed_cost_unseen_test"]["net_return_pct"] for f in scored)
    max_drawdown = max((f["unseen_test"]["max_drawdown_pct"] for f in scored), default=100.0)
    max_stress_drawdown = max((f["stressed_cost_unseen_test"]["max_drawdown_pct"] for f in scored), default=100.0)
    gate = (
        len(scored) == 3 and len(positive) >= 2 and len(stress_positive) >= 2
        and aggregate_return > 0 and aggregate_stress_return > 0
        and max_drawdown <= 15 and max_stress_drawdown <= 18
    )
    return {
        "engine": "BTC ADX Regime + Liquidity Sweep + Robust Walk-Forward Optimizer",
        "status": "PASS_RESEARCH_GATE" if gate else "FAIL_RESEARCH_GATE",
        "authorization": "RESEARCH_ONLY_NOT_A_LIVE_SIGNAL",
        "data_candles": n, "fee_bps_per_side": fee_bps, "slippage_bps_per_side": slippage_bps,
        "parameter_search_count": sum(1 for _ in parameter_grid()),
        "selection_method": "Median performance across three chronological training subwindows; no test-fold tuning.",
        "strategy_components": [
            "EMA trend structure with Wilder ADX strength confirmation",
            "Low-ADX range-only liquidity sweep and reclaim with volume confirmation",
            "ATR stop-loss and risk/reward take-profit",
            "Maximum holding period and conservative stop-first intrabar assumption",
            "Out-of-sample test repeated at 1.5x fee and slippage assumptions"
        ],
        "folds": folds,
        "summary": {
            "scored_folds": len(scored), "positive_unseen_folds": len(positive),
            "positive_stressed_unseen_folds": len(stress_positive),
            "aggregate_unseen_return_pct": round(aggregate_return, 4),
            "aggregate_stressed_unseen_return_pct": round(aggregate_stress_return, 4),
            "max_unseen_drawdown_pct": round(max_drawdown, 4),
            "max_stressed_unseen_drawdown_pct": round(max_stress_drawdown, 4)
        },
        "risk_model_notes": [
            "Open positions are marked to market each candle for drawdown measurement.",
            "Stop gaps fill at the adverse candle open; same-candle stop/target ambiguity is resolved stop-first.",
            "Fees and slippage apply on both sides; stress test multiplies both assumptions by 1.5.",
            "This OHLCV model does not include funding, queue position, market impact or liquidation mechanics."
        ],
        "warning": "Historical walk-forward results do not guarantee future profit. A PASS is research evidence only, not live authorization or a profit guarantee. This module never places orders."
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
