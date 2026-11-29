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


def squeeze_release_signal(candles, i, atrs, volume_multiple=1.0):
    """Causal volatility-compression then range-expansion breakout detector."""
    if i < 60 or i >= len(candles) or atrs[i] is None:
        return 0, "insufficient squeeze history"
    baseline = [x for x in atrs[i-60:i-20] if x is not None and x > 0]
    compressed = [x for x in atrs[i-5:i] if x is not None and x > 0]
    if len(baseline) < 30 or len(compressed) < 4:
        return 0, "insufficient ATR observations"
    baseline_atr = sum(baseline) / len(baseline)
    compressed_atr = sum(compressed) / len(compressed)
    if compressed_atr > baseline_atr * 0.80:
        return 0, "no prior volatility squeeze"
    if atrs[i] < compressed_atr * 1.20:
        return 0, "volatility expansion not confirmed"
    prior = candles[i-20:i]
    prior_high = max(x["high"] for x in prior)
    prior_low = min(x["low"] for x in prior)
    avg_volume = sum(x["volume"] for x in prior[-14:]) / 14.0
    if avg_volume > 0 and candles[i]["volume"] < avg_volume * volume_multiple:
        return 0, "breakout volume not confirmed"
    if candles[i]["close"] > prior_high:
        return 1, "volatility squeeze release bullish range breakout"
    if candles[i]["close"] < prior_low:
        return -1, "volatility squeeze release bearish range breakdown"
    return 0, "squeeze release without confirmed range break"


def entry_setup(candles, i, fast, slow, momentum, atrs, params):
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
    mode = params.get("strategy_mode", "trend_range")
    previous_close = candles[i - 1]["close"]
    previous_fast = fast[i - 1]

    if mode == "squeeze_breakout":
        squeeze_side, squeeze_reason = squeeze_release_signal(
            candles, i, atrs, params["volume_multiple"])
        if squeeze_side == 1 and fast[i] > slow[i] and momentum[i] >= 50:
            return 1, "SQUEEZE_BREAKOUT", squeeze_reason
        if squeeze_side == -1 and fast[i] < slow[i] and momentum[i] <= 50:
            return -1, "SQUEEZE_BREAKOUT", squeeze_reason
    elif mode == "trend_pullback":
        # Enter only on a fresh reclaim/rejection of the fast EMA in the
        # direction of an established slow/fast EMA trend.
        if fast[i] > slow[i] and previous_close <= previous_fast and close > fast[i] and 45 <= momentum[i] <= params["trend_rsi_long"]:
            return 1, "PULLBACK", "bull trend EMA pullback reclaim"
        if fast[i] < slow[i] and previous_close >= previous_fast and close < fast[i] and params["trend_rsi_short"] <= momentum[i] <= 55:
            return -1, "PULLBACK", "bear trend EMA pullback rejection"
    elif mode == "breakout":
        # Close-confirmed range expansion; compare only with bars before i.
        breakout_volume_ok = avg_volume <= 0 or row["volume"] >= avg_volume * params["volume_multiple"]
        if fast[i] > slow[i] and close > prior_high and breakout_volume_ok and momentum[i] >= 52:
            return 1, "BREAKOUT", "bull trend 20-bar close breakout + volume"
        if fast[i] < slow[i] and close < prior_low and breakout_volume_ok and momentum[i] <= 48:
            return -1, "BREAKOUT", "bear trend 20-bar close breakout + volume"
    else:
        if trend:
            if fast[i] > slow[i] and close > fast[i] and 50 <= momentum[i] <= params["trend_rsi_long"]:
                return 1, "TREND", "EMA trend + RSI momentum"
            if fast[i] < slow[i] and close < fast[i] and params["trend_rsi_short"] <= momentum[i] <= 50:
                return -1, "TREND", "EMA trend + RSI momentum"
        else:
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
    cost = (fee_bps + slippage_bps) / 10000.0
    equity, peak, max_dd = 1.0, 1.0, 0.0
    trades, completed, position, regimes = [], [], None, {"TREND": 0, "RANGE": 0, "PULLBACK": 0, "BREAKOUT": 0, "SQUEEZE_BREAKOUT": 0}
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
                completed.append({"side": side, "net": net, "strategy_family": position["strategy_family"], "setup_regime": position["setup_regime"]})
                equity *= max(0.0, 1.0 + net)
                position = None
        if not position:
            side, regime, _ = entry_setup(candles, i, fast, slow, momentum, atrs, params)
            direction_mode = params.get("direction_mode", "both")
            if direction_mode == "long_only" and side < 0:
                side = 0
            elif direction_mode == "short_only" and side > 0:
                side = 0
            if side:
                next_open = candles[i + 1]["open"]
                entry = next_open * (1.0 + side * cost)
                risk = atrs[i] * params["stop_atr"]
                position = {"side": side, "entry": entry,
                            "stop": next_open - side * risk,
                            "target": next_open + side * risk * params["reward_risk"],
                            "entry_index": i + 1, "strategy_family": params.get("strategy_mode", "unspecified"), "setup_regime": regime}
                regimes[regime] += 1
        peak = max(peak, equity)
        if peak:
            max_dd = max(max_dd, (peak - equity) / peak)
    if position:
        last = candles[-1]["close"] * (1.0 - position["side"] * cost)
        net = position["side"] * (last / position["entry"] - 1.0)
        trades.append(net)
        completed.append({"side": position["side"], "net": net, "strategy_family": position["strategy_family"], "setup_regime": position["setup_regime"]})
        equity *= max(0.0, 1.0 + net)
        peak = max(peak, equity)
        if peak:
            max_dd = max(max_dd, (peak - equity) / peak)
    wins = sum(x > 0 for x in trades)
    gross_win, gross_loss = sum(x for x in trades if x > 0), abs(sum(x for x in trades if x < 0))

    # Side-level attribution identifies whether LONG or SHORT trades are
    # responsible for a negative edge. Keep it diagnostic; it never changes
    # candidate selection or relaxes the profitability gate.
    side_stats = {}
    for side_name, side_value in (("LONG", 1), ("SHORT", -1)):
        values = [x["net"] for x in completed if x["side"] == side_value]
        side_wins = [x for x in values if x > 0]
        side_losses = [x for x in values if x < 0]
        gross_side_loss = abs(sum(side_losses))
        side_stats[side_name] = {
            "trades": len(values),
            "win_rate_pct": round(100 * len(side_wins) / len(values), 2) if values else 0.0,
            "net_return_pct_compounded": round((math.prod(1.0 + x for x in values) - 1.0) * 100, 4) if values else 0.0,
            "profit_factor": round(sum(side_wins) / gross_side_loss, 4) if gross_side_loss else (999.0 if side_wins else 0.0),
            "average_win_pct": round(sum(side_wins) / len(side_wins) * 100, 4) if side_wins else 0.0,
            "average_loss_pct": round(sum(side_losses) / len(side_losses) * 100, 4) if side_losses else 0.0
        }
    # Attribute realized net results to the strategy family and setup regime.
    # These are diagnostics only; they do not alter optimizer selection or gates.
    def grouped_attribution(field, labels):
        output = {}
        for label in labels:
            values = [x["net"] for x in completed if x.get(field) == label]
            wins_for_group = [x for x in values if x > 0]
            losses_for_group = [x for x in values if x < 0]
            gross_loss_for_group = abs(sum(losses_for_group))
            output[label] = {
                "trades": len(values),
                "net_return_pct_compounded": round((math.prod(1.0 + x for x in values) - 1.0) * 100, 4) if values else 0.0,
                "profit_factor": round(sum(wins_for_group) / gross_loss_for_group, 4) if gross_loss_for_group else (999.0 if wins_for_group else 0.0),
                "win_rate_pct": round(100.0 * len(wins_for_group) / len(values), 2) if values else 0.0
            }
        return output

    family_stats = grouped_attribution(
        "strategy_family", ("trend_range", "trend_pullback", "breakout", "squeeze_breakout", "unspecified")
    )
    setup_stats = grouped_attribution(
        "setup_regime", ("TREND", "RANGE", "PULLBACK", "BREAKOUT", "SQUEEZE_BREAKOUT")
    )
    return {
        "trades": len(trades), "win_rate_pct": round(100 * wins / len(trades), 2) if trades else 0.0,
        "net_return_pct": round((equity - 1.0) * 100, 4),
        "max_drawdown_pct": round(max_dd * 100, 4),
        "profit_factor": round(gross_win / gross_loss, 4) if gross_loss else (999.0 if gross_win else 0.0),
        "trend_entries": regimes["TREND"], "range_sweep_entries": regimes["RANGE"],
        "pullback_entries": regimes["PULLBACK"], "breakout_entries": regimes["BREAKOUT"],
        "squeeze_breakout_entries": regimes["SQUEEZE_BREAKOUT"],
        "strategy_entry_counts": regimes,
        "directional_attribution": side_stats,
        "strategy_family_attribution": family_stats,
        "setup_regime_attribution": setup_stats
    }


def parameter_grid():
    # Keep the three strategy families in one chronological optimizer run.
    # 4 families x 3 fast EMAs x 3 slow EMAs x 2 spreads x 2 stops
    # x 2 reward/risk values x 2 volume filters = 576 combinations
    for mode, direction, fast, slow, spread, stop, rr in itertools.product(
        ("trend_range", "trend_pullback", "breakout", "squeeze_breakout"),
        ("both", "long_only", "short_only"),
        (8, 12, 18), (40, 60, 80), (0.25, 0.45),
        (1.25, 1.75), (1.5, 2.0)
    ):
        if fast < slow:
            yield {"strategy_mode": mode, "direction_mode": direction, "fast": fast, "slow": slow, "rsi_period": 14, "atr_period": 14,
                   "trend_atr_spread": spread, "trend_rsi_long": 68, "trend_rsi_short": 32,
                   "range_rsi_low": 35, "range_rsi_high": 65, "volume_multiple": 1.0,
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
        diagnostics = []
        rejection_counts = {"too_few_trades": 0, "non_positive_return": 0,
                            "profit_factor_not_above_one": 0, "drawdown_above_15_pct": 0}
        tested = 0
        for params in parameter_grid():
            result = simulate(train, params, fee_bps, slippage_bps, score_start=200)
            tested += 1
            # Keep a ranked diagnostic trail for failed candidates, but never
            # forward a candidate unless every pre-registered training gate passes.
            objective = (result["net_return_pct"] - 0.75 * result["max_drawdown_pct"]
                         + min(result["profit_factor"], 3.0) * 0.5)
            diagnostics.append((objective, params, result))
            qualified = True
            if result["trades"] < 10:
                rejection_counts["too_few_trades"] += 1
                qualified = False
            if result["net_return_pct"] <= 0:
                rejection_counts["non_positive_return"] += 1
                qualified = False
            if result["profit_factor"] <= 1.0:
                rejection_counts["profit_factor_not_above_one"] += 1
                qualified = False
            if result["max_drawdown_pct"] > 15.0:
                rejection_counts["drawdown_above_15_pct"] += 1
                qualified = False
            if qualified:
                candidates.append((objective, params, result))
        best_diagnostics = [
            {"parameters": params, "training": result, "objective_diagnostic_only": round(score, 4)}
            for score, params, result in sorted(diagnostics, key=lambda x: x[0], reverse=True)[:5]
        ]
        if not candidates:
            folds.append({
                "fold": fold_no,
                "status": "NO_QUALIFIED_TRAINING_EDGE",
                "training_candidates_tested": tested,
                "rejection_counts_not_mutually_exclusive": rejection_counts,
                "best_rejected_candidates_diagnostic_only": best_diagnostics,
                "qualification": {
                    "minimum_trades": 10,
                    "net_return_pct": "> 0 after costs",
                    "profit_factor": "> 1.0",
                    "max_drawdown_pct": "<= 15.0"
                },
                "action": "NO_TRADE; diagnostics are not eligible for forwarding because they failed one or more training gates"
            })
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
        "engine": "BTC Multi-Family Regime, Pullback, Breakout + Liquidity Sweep ATR Walk-Forward Optimizer",
        "status": "PASS_RESEARCH_GATE" if gate else "FAIL_RESEARCH_GATE",
        "authorization": "RESEARCH_ONLY_NOT_A_LIVE_SIGNAL",
        "data_candles": n, "fee_bps_per_side": fee_bps, "slippage_bps_per_side": slippage_bps,
        "strategy_families_tested": ["trend_range", "trend_pullback", "breakout", "squeeze_breakout"],
        "direction_modes_tested": ["both", "long_only", "short_only"],
        "candidate_grid_size": 864,
        "strategy_components": ["trend/range regime separation", "trend EMA pullback reclaim/rejection", "20-bar close breakout with volume confirmation", "20-bar liquidity sweep and reclaim with volume confirmation", "ATR-compression then ATR-expansion squeeze breakout with range/volume confirmation",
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
