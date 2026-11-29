#!/usr/bin/env python3
"""Cost-aware walk-forward research optimizer for BTCUSDT OHLCV candles.

Input: JSON array of closed candles: [{time, open, high, low, close, volume}, ...]
No exchange credentials, no order placement. Results are research only.
"""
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
    gains, losses = [], []
    for a, b in zip(values[:-1], values[1:]):
        gains.append(max(float(b) - float(a), 0.0))
        losses.append(max(float(a) - float(b), 0.0))
    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period
    out = [50.0] * period
    def value(g, l):
        return 100.0 if l == 0 and g > 0 else (50.0 if l == 0 else 100.0 - 100.0 / (1.0 + g / l))
    out.append(value(avg_gain, avg_loss))
    for i in range(period, len(gains)):
        avg_gain = (avg_gain * (period - 1) + gains[i]) / period
        avg_loss = (avg_loss * (period - 1) + losses[i]) / period
        out.append(value(avg_gain, avg_loss))
    return out[:len(values)]


def validate_candles(candles):
    if not isinstance(candles, list) or len(candles) < 500:
        raise ValueError("At least 500 closed candles are required for three walk-forward folds")
    previous = None
    clean = []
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


def simulate(candles, params, fee_bps=5.0, slippage_bps=2.0, score_start=0):
    """One-position-at-a-time EMA trend strategy; signal at close, fill next open.

    Indicators are calculated on the full input, while score_start allows a
    preceding context window to warm them up without scoring warm-up trades.
    """
    closes = [c["close"] for c in candles]
    fast = ema(closes, params["fast"])
    slow = ema(closes, params["slow"])
    momentum = rsi(closes, params["rsi_period"])
    position, entry, equity = 0, 0.0, 1.0
    trades, curve = [], [equity]
    cost = (fee_bps + slippage_bps) / 10000.0
    for i in range(max(1, score_start), len(candles) - 1):
        desired = position
        if fast[i] > slow[i] and momentum[i] >= params["long_rsi"]:
            desired = 1
        elif fast[i] < slow[i] and momentum[i] <= params["short_rsi"]:
            desired = -1
        else:
            desired = 0
        if desired != position:
            if position:
                exit_price = candles[i + 1]["open"] * (1.0 - position * cost)
                gross = position * (exit_price / entry - 1.0)
                net = gross
                equity *= max(0.0, 1.0 + net)
                trades.append(net)
            if desired:
                entry = candles[i + 1]["open"] * (1.0 + desired * cost)
            position = desired
        curve.append(equity)
    if position:
        exit_price = candles[-1]["close"] * (1.0 - position * cost)
        net = position * (exit_price / entry - 1.0)
        equity *= max(0.0, 1.0 + net)
        trades.append(net)
    peak, max_dd = 1.0, 0.0
    for point in curve + [equity]:
        peak = max(peak, point)
        if peak:
            max_dd = max(max_dd, (peak - point) / peak)
    wins = sum(1 for x in trades if x > 0)
    return {
        "trades": len(trades), "win_rate_pct": round(100 * wins / len(trades), 2) if trades else 0.0,
        "net_return_pct": round((equity - 1.0) * 100, 4),
        "max_drawdown_pct": round(max_dd * 100, 4),
        "profit_factor": round(sum(x for x in trades if x > 0) / abs(sum(x for x in trades if x < 0)), 4)
            if any(x < 0 for x in trades) else (999.0 if any(x > 0 for x in trades) else 0.0),
    }


def parameter_grid():
    for fast, slow, long_rsi, short_rsi in itertools.product(
        (8, 12, 18), (30, 50, 80), (50, 52), (48, 50)
    ):
        if fast < slow and short_rsi < long_rsi:
            yield {"fast": fast, "slow": slow, "rsi_period": 14,
                   "long_rsi": long_rsi, "short_rsi": short_rsi}


def walk_forward(candles, fee_bps=5.0, slippage_bps=2.0):
    if fee_bps < 0 or slippage_bps < 0:
        raise ValueError("Fees and slippage must be non-negative")
    candles = validate_candles(candles)
    n = len(candles)
    # Three chronological folds: optimize only on each training segment,
    # then score the immediately following unseen segment.
    folds = []
    boundaries = [(0, int(n * .50), int(n * .67)),
                  (0, int(n * .67), int(n * .83)),
                  (0, int(n * .83), n)]
    for fold_no, (train_start, train_end, test_end) in enumerate(boundaries, 1):
        train = candles[train_start:train_end]
        test = candles[train_end:test_end]
        if len(train) < 250 or len(test) < 50:
            continue
        candidates = []
        for params in parameter_grid():
            result = simulate(train, params, fee_bps, slippage_bps, score_start=200)
            if result["trades"] >= 5:
                # Favor positive net return while penalizing drawdown.
                objective = result["net_return_pct"] - 0.75 * result["max_drawdown_pct"]
                candidates.append((objective, params, result))
        if not candidates:
            folds.append({"fold": fold_no, "status": "INSUFFICIENT_TRAINING_TRADES"})
            continue
        _, best_params, train_result = max(candidates, key=lambda x: x[0])
        # Warm indicators with the preceding 200 training candles; score test only.
        test_context = train[-200:] + test
        test_result = simulate(test_context, best_params, fee_bps, slippage_bps, score_start=200)
        folds.append({"fold": fold_no, "status": "SCORED", "parameters": best_params,
                      "training": train_result, "unseen_test": test_result})
    scored = [f for f in folds if f.get("status") == "SCORED"]
    positive = [f for f in scored if f["unseen_test"]["net_return_pct"] > 0
                and f["unseen_test"]["trades"] >= 3]
    gate = (len(scored) == 3 and len(positive) >= 2
            and sum(f["unseen_test"]["net_return_pct"] for f in scored) > 0
            and max(f["unseen_test"]["max_drawdown_pct"] for f in scored) <= 15)
    return {
        "engine": "BTC Walk-Forward Optimizer",
        "status": "PASS_RESEARCH_GATE" if gate else "FAIL_RESEARCH_GATE",
        "authorization": "RESEARCH_ONLY_NOT_A_LIVE_SIGNAL",
        "data_candles": n, "fee_bps_per_side": fee_bps,
        "slippage_bps_per_side": slippage_bps,
        "folds": folds,
        "summary": {"scored_folds": len(scored), "positive_unseen_folds": len(positive),
                    "aggregate_unseen_return_pct": round(sum(
                        f["unseen_test"]["net_return_pct"] for f in scored), 4)},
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
