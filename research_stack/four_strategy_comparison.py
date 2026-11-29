#!/usr/bin/env python3
"""Independent four-strategy BTC perpetual research; no live orders or signal approval."""
import argparse
import json
import math
from pathlib import Path

STRATEGIES = ("ema_pullback", "donchian_breakout", "rsi_reversion", "macd_momentum")
TIMEFRAMES = {"5m": 300_000, "15m": 900_000, "1h": 3_600_000}


def ema(values, period):
    alpha = 2.0 / (period + 1.0)
    out = [None] * len(values)
    if not values:
        return out
    out[0] = float(values[0])
    for i in range(1, len(values)):
        out[i] = alpha * float(values[i]) + (1 - alpha) * out[i - 1]
    return out


def rsi(values, period=14):
    out = [None] * len(values)
    if len(values) <= period:
        return out
    changes = [values[i] - values[i - 1] for i in range(1, len(values))]
    gain = sum(max(x, 0) for x in changes[:period]) / period
    loss = sum(max(-x, 0) for x in changes[:period]) / period
    def value(g, l):
        return 100.0 if l == 0 and g else (50.0 if l == 0 else 100 - 100 / (1 + g / l))
    out[period] = value(gain, loss)
    for i in range(period + 1, len(values)):
        change = changes[i - 1]
        gain = (gain * (period - 1) + max(change, 0)) / period
        loss = (loss * (period - 1) + max(-change, 0)) / period
        out[i] = value(gain, loss)
    return out


def macd(values, fast=12, slow=26, signal=9):
    a, b = ema(values, fast), ema(values, slow)
    line = [x - y for x, y in zip(a, b)]
    sig = ema(line, signal)
    return line, sig


def validate(rows):
    if not isinstance(rows, list) or len(rows) < 600:
        raise ValueError("At least 600 chronological closed candles are required")
    clean, previous = [], None
    for row in rows:
        item = {k: float(row[k]) for k in ("open", "high", "low", "close", "volume")}
        stamp = int(row["time"])
        if not all(math.isfinite(v) for v in item.values()):
            raise ValueError("Non-finite OHLCV")
        if min(item[k] for k in ("open", "high", "low", "close")) <= 0 or item["volume"] < 0:
            raise ValueError("Invalid OHLCV")
        if item["high"] < max(item["open"], item["close"], item["low"]) or item["low"] > min(item["open"], item["close"]):
            raise ValueError("Invalid candle range")
        if previous is not None and stamp <= previous:
            raise ValueError("Timestamps must be strictly increasing")
        previous = stamp
        clean.append({"time": stamp, **item})
    return clean


def resample(rows, timeframe):
    """Aggregate only complete, gap-free UTC buckets from completed 5m candles."""
    if timeframe == "5m":
        return rows
    width = TIMEFRAMES[timeframe]
    source_ms = TIMEFRAMES["5m"]
    factor = width // source_ms
    buckets = {}
    for row in rows:
        key = (row["time"] // width) * width
        buckets.setdefault(key, []).append(row)
    result = []
    for stamp, group in sorted(buckets.items()):
        if len(group) != factor:
            continue
        if any(group[i]["time"] - group[i - 1]["time"] != source_ms for i in range(1, factor)):
            continue
        if group[0]["time"] != stamp:
            continue
        result.append({"time": stamp, "open": group[0]["open"],
                       "high": max(x["high"] for x in group),
                       "low": min(x["low"] for x in group),
                       "close": group[-1]["close"],
                       "volume": sum(x["volume"] for x in group)})
    return result


def signal_at(rows, i, strategy, indicators):
    close = rows[i]["close"]
    prev = rows[i - 1]["close"]
    e20, e50, r, m, s = (indicators[k][i] for k in ("ema20", "ema50", "rsi", "macd", "macd_signal"))
    pe20, pr, pm, ps = (indicators[k][i - 1] for k in ("ema20", "rsi", "macd", "macd_signal"))
    if any(x is None for x in (e20, e50, r, m, s, pe20, pr, pm, ps)):
        return 0
    if strategy == "ema_pullback":
        if e20 > e50 and prev <= pe20 and close > e20 and 45 <= r <= 65:
            return 1
        if e20 < e50 and prev >= pe20 and close < e20 and 35 <= r <= 55:
            return -1
    elif strategy == "donchian_breakout":
        prior = rows[max(0, i - 20):i]
        if len(prior) == 20 and close > max(x["high"] for x in prior):
            return 1
        if len(prior) == 20 and close < min(x["low"] for x in prior):
            return -1
    elif strategy == "rsi_reversion":
        if pr < 30 <= r:
            return 1
        if pr > 70 >= r:
            return -1
    elif strategy == "macd_momentum":
        if pm <= ps and m > s and close > e50:
            return 1
        if pm >= ps and m < s and close < e50:
            return -1
    return 0


def evaluate(rows, strategy, start, end, fee_bps, slippage_bps, funding_bps_8h,
             stress=1.0, hold_bars=12):
    closes = [x["close"] for x in rows]
    indicators = {"ema20": ema(closes, 20), "ema50": ema(closes, 50),
                  "rsi": rsi(closes), "macd": None, "macd_signal": None}
    indicators["macd"], indicators["macd_signal"] = macd(closes)
    trades, i = [], max(start, 50)
    while i < min(end - 1, len(rows) - 1):
        side = signal_at(rows, i, strategy, indicators)
        if not side:
            i += 1
            continue
        entry_i = i + 1
        exit_i = min(entry_i + hold_bars, end - 1, len(rows) - 1)
        entry, exit_price = rows[entry_i]["open"], rows[exit_i]["close"]
        if entry <= 0 or exit_price <= 0:
            i += 1
            continue
        held_hours = max(0.0, (rows[exit_i]["time"] - rows[entry_i]["time"]) / 3_600_000)
        round_trip_cost = 2 * (fee_bps + slippage_bps) * stress / 10000
        funding_cost = funding_bps_8h * stress / 10000 * held_hours / 8
        gross = side * (exit_price / entry - 1)
        net = gross - round_trip_cost - funding_cost
        trades.append({"side": "LONG" if side == 1 else "SHORT",
                       "net_return_pct": net * 100, "bars_held": exit_i - entry_i})
        i = exit_i + 1
    return metrics(trades)


def metrics(trades):
    returns = [x["net_return_pct"] for x in trades]
    wins = [x for x in returns if x > 0]
    losses = [x for x in returns if x < 0]
    equity, peak, max_dd = 1.0, 1.0, 0.0
    for ret in returns:
        equity *= max(0.0, 1 + ret / 100)
        peak = max(peak, equity)
        max_dd = max(max_dd, (peak - equity) / peak if peak else 0)
    gross_win, gross_loss = sum(wins), abs(sum(losses))
    return {"trades": len(trades), "win_rate_pct": round(100 * len(wins) / len(returns), 2) if returns else 0.0,
            "avg_net_return_pct": round(sum(returns) / len(returns), 5) if returns else 0.0,
            "compounded_net_return_pct": round((equity - 1) * 100, 5),
            "max_drawdown_pct": round(max_dd * 100, 5),
            "profit_factor": round(gross_win / gross_loss, 4) if gross_loss else (999.0 if gross_win else 0.0)}


def run_research(raw, fee_bps=5.0, slippage_bps=2.0, funding_bps_8h=1.0):
    base = validate(raw)
    if min(fee_bps, slippage_bps, funding_bps_8h) < 0:
        raise ValueError("Cost assumptions cannot be negative")
    output = {"status": "RESEARCH_ONLY_NOT_VALIDATED", "authorization": "NO_LIVE_SIGNAL_NO_ORDERS",
              "source": "OKX BTC/USDT perpetual 5m OHLCV; proxy only, not Binance execution data",
              "cost_assumptions": {"fee_bps_per_side": fee_bps, "slippage_bps_per_side": slippage_bps,
                                   "conservative_funding_bps_per_8h": funding_bps_8h,
                                   "funding_note": "Flat conservative estimate; replace with historical realized funding before live claims."},
              "timeframes": {}}
    for timeframe in TIMEFRAMES:
        rows = resample(base, timeframe)
        if len(rows) < 600:
            output["timeframes"][timeframe] = {"status": "INSUFFICIENT_DATA", "candles": len(rows)}
            continue
        n = len(rows)
        windows = [(int(n * .50), int(n * .67)), (int(n * .67), int(n * .83)), (int(n * .83), n)]
        tf_result = {"candles": n, "strategies": {}}
        for strategy in STRATEGIES:
            folds = []
            for fold, (start, end) in enumerate(windows, 1):
                folds.append({"fold": fold,
                              "base": evaluate(rows, strategy, start, end, fee_bps, slippage_bps, funding_bps_8h),
                              "stress_1_5x": evaluate(rows, strategy, start, end, fee_bps, slippage_bps, funding_bps_8h, stress=1.5)})
            all_base = [x for f in folds for x in []]
            combined_base = evaluate(rows, strategy, windows[0][0], windows[-1][1], fee_bps, slippage_bps, funding_bps_8h)
            combined_stress = evaluate(rows, strategy, windows[0][0], windows[-1][1], fee_bps, slippage_bps, funding_bps_8h, stress=1.5)
            direction = {}
            for side in ("LONG", "SHORT"):
                side_trades = []
                # Directional metrics are collected on the same untouched OOS interval.
                start, end = windows[0][0], windows[-1][1]
                closes = [x["close"] for x in rows]
                ind = {"ema20": ema(closes, 20), "ema50": ema(closes, 50), "rsi": rsi(closes)}
                ind["macd"], ind["macd_signal"] = macd(closes)
                i = max(start, 50)
                while i < min(end - 1, len(rows) - 1):
                    signal = signal_at(rows, i, strategy, ind)
                    if signal == (1 if side == "LONG" else -1):
                        ei, xi = i + 1, min(i + 1 + 12, end - 1)
                        held = max(0.0, (rows[xi]["time"] - rows[ei]["time"]) / 3_600_000)
                        gross = signal * (rows[xi]["close"] / rows[ei]["open"] - 1)
                        net = gross - 2 * (fee_bps + slippage_bps) / 10000 - funding_bps_8h / 10000 * held / 8
                        side_trades.append({"side": side, "net_return_pct": net * 100})
                        i = xi + 1
                    else:
                        i += 1
                side_result = metrics(side_trades)
                side_result["status"] = ("PASS_DIRECTIONAL_RESEARCH_ONLY"
                    if side_result["trades"] >= 30 and side_result["avg_net_return_pct"] > 0
                    and side_result["win_rate_pct"] >= 50 and side_result["profit_factor"] > 1
                    and side_result["max_drawdown_pct"] <= 15
                    else "FAIL_DIRECTIONAL_RESEARCH_GATE")
                direction[side] = side_result
            # Gate is deliberately strict and is evidence-only, never production authorization.
            fold_returns = [f["base"]["avg_net_return_pct"] for f in folds if f["base"]["trades"]]
            fold_stress = [f["stress_1_5x"]["avg_net_return_pct"] for f in folds if f["stress_1_5x"]["trades"]]
            research_pass = (combined_base["trades"] >= 30 and combined_base["avg_net_return_pct"] > 0
                             and combined_base["win_rate_pct"] >= 50 and combined_base["profit_factor"] > 1
                             and combined_base["max_drawdown_pct"] <= 15
                             and len(fold_returns) == 3 and sum(x > 0 for x in fold_returns) >= 2
                             and len(fold_stress) == 3 and sum(x > 0 for x in fold_stress) >= 2
                             and combined_stress["avg_net_return_pct"] > 0)
            tf_result["strategies"][strategy] = {"status": "PASS_RESEARCH_ONLY" if research_pass else "FAIL_RESEARCH_GATE",
                "folds": folds, "combined_oos": combined_base, "combined_oos_stress_1_5x": combined_stress,
                "by_direction": direction}
        output["timeframes"][timeframe] = tf_result
    output["warning"] = ("No result authorizes live trading. 5m/15m/1h are derived from the same OKX 5m source; "
                         "flat funding is an assumption, not historical funding. Verify Binance fills, funding, spread, "
                         "market impact and liquidation before any live decision.")
    return output


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("candles", help="JSON file with closed 5m OHLCV candles")
    parser.add_argument("--fee-bps", type=float, default=5.0)
    parser.add_argument("--slippage-bps", type=float, default=2.0)
    parser.add_argument("--funding-bps-8h", type=float, default=1.0)
    parser.add_argument("--output", default="four_strategy_comparison.json")
    args = parser.parse_args()
    data = json.loads(Path(args.candles).read_text(encoding="utf-8"))
    report = run_research(data, args.fee_bps, args.slippage_bps, args.funding_bps_8h)
    Path(args.output).write_text(json.dumps(report, indent=2, allow_nan=False), encoding="utf-8")
    print(json.dumps({"status": report["status"], "timeframes": {
        tf: {s: x.get("status") for s, x in v.get("strategies", {}).items()}
        for tf, v in report["timeframes"].items()}}, indent=2))


if __name__ == "__main__":
    main()
