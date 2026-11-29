#!/usr/bin/env python3
"""Triple-barrier meta-label dataset builder. Research-only; never places orders.

Input candidates must contain signal_index, side (+1/-1), entry_price, atr,
and a features mapping computed only from information available at signal time.
"""
import argparse
import json
import math
from pathlib import Path


def triple_barrier_label(candles, candidate, horizon=24, stop_atr=1.0,
                         target_atr=1.5, round_trip_cost_bps=14.0):
    """Return a leakage-safe event label; stop wins same-candle TP/SL ambiguity."""
    if horizon < 1 or stop_atr <= 0 or target_atr <= 0 or round_trip_cost_bps < 0:
        raise ValueError("Invalid barrier or cost configuration")
    idx = int(candidate["signal_index"])
    side = int(candidate["side"])
    entry = float(candidate["entry_price"])
    atr = float(candidate["atr"])
    if side not in (-1, 1) or idx < 0 or idx >= len(candles):
        raise ValueError("Invalid signal index or side")
    if not all(math.isfinite(x) and x > 0 for x in (entry, atr)):
        raise ValueError("Entry and ATR must be finite and positive")
    stop = entry - side * stop_atr * atr
    target = entry + side * target_atr * atr
    end = min(len(candles), idx + 1 + horizon)
    if idx + 1 >= end:
        return None
    for j in range(idx + 1, end):
        bar = candles[j]
        high, low = float(bar["high"]), float(bar["low"])
        stop_hit = low <= stop if side == 1 else high >= stop
        target_hit = high >= target if side == 1 else low <= target
        if stop_hit:  # conservative same-bar collision policy
            return {"label": 0, "exit_index": j, "barrier": "STOP",
                    "gross_return_pct": round(side * (stop / entry - 1) * 100, 6)}
        if target_hit:
            return {"label": 1, "exit_index": j, "barrier": "TARGET",
                    "gross_return_pct": round(side * (target / entry - 1) * 100, 6)}
    exit_price = float(candles[end - 1]["close"])
    gross = side * (exit_price / entry - 1.0)
    net = gross - round_trip_cost_bps / 10000.0
    return {"label": int(net > 0), "exit_index": end - 1, "barrier": "TIME",
            "gross_return_pct": round(gross * 100, 6),
            "net_return_pct": round(net * 100, 6)}


def build_dataset(candles, candidates, horizon=24, stop_atr=1.0,
                  target_atr=1.5, round_trip_cost_bps=14.0):
    rows = []
    for c in candidates:
        outcome = triple_barrier_label(candles, c, horizon, stop_atr,
                                       target_atr, round_trip_cost_bps)
        if outcome is None:
            continue
        features = c.get("features")
        if not isinstance(features, dict) or not features:
            raise ValueError("Every candidate needs a non-empty signal-time features mapping")
        clean = {}
        for key, value in features.items():
            number = float(value)
            if not math.isfinite(number):
                raise ValueError(f"Non-finite feature: {key}")
            clean[str(key)] = number
        rows.append({"signal_index": int(c["signal_index"]),
                     "exit_index": outcome["exit_index"],
                     "side": int(c["side"]), "features": clean, **outcome})
    return rows


def purged_time_splits(rows, n_splits=3, embargo_bars=24):
    """Expanding chronological splits; purge training labels overlapping test start."""
    if n_splits < 2 or embargo_bars < 0:
        raise ValueError("Need at least two splits and non-negative embargo")
    ordered = sorted(rows, key=lambda r: r["signal_index"])
    if len(ordered) < n_splits * 3:
        raise ValueError("Insufficient labelled events for requested splits")
    chunk = len(ordered) // (n_splits + 1)
    splits = []
    for fold in range(n_splits):
        test_start = chunk * (fold + 1)
        test_end = len(ordered) if fold == n_splits - 1 else chunk * (fold + 2)
        test = ordered[test_start:test_end]
        cutoff = test[0]["signal_index"] - embargo_bars
        train = [r for r in ordered[:test_start] if r["exit_index"] < cutoff]
        if train and test:
            splits.append({"fold": fold + 1, "train": train, "test": test})
    return splits


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("input", help="JSON with candles and candidates arrays")
    parser.add_argument("--output", default="triple_barrier_dataset.json")
    parser.add_argument("--horizon", type=int, default=24)
    parser.add_argument("--stop-atr", type=float, default=1.0)
    parser.add_argument("--target-atr", type=float, default=1.5)
    parser.add_argument("--cost-bps", type=float, default=14.0)
    args = parser.parse_args()
    source = json.loads(Path(args.input).read_text(encoding="utf-8"))
    rows = build_dataset(source["candles"], source["candidates"], args.horizon,
                         args.stop_atr, args.target_atr, args.cost_bps)
    report = {"status": "DATASET_ONLY_NOT_A_PROFITABILITY_PASS",
              "rows": len(rows), "positive_labels": sum(r["label"] for r in rows),
              "negative_labels": sum(1-r["label"] for r in rows),
              "rows_data": rows,
              "warning": "Labels are research targets, not live signals. Features must be point-in-time and all model selection must remain inside purged chronological training folds."}
    Path(args.output).write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps({k: report[k] for k in ("status", "rows", "positive_labels", "negative_labels")}, indent=2))


if __name__ == "__main__":
    main()
