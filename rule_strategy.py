#!/usr/bin/env python3
"""Independent, deterministic BTC Futures rule strategy with an honest OOS gate.

This strategy is an alternative to the weak ML classifier, not a bypass:
it must earn authorization from its own chronological, cost-aware backtest.
It is signal-only and never places orders.
"""
from __future__ import annotations

COST_ROUND_TRIP = 0.0014
MIN_OOS_TRADES = 30
HORIZONS = (3, 6, 12, 24, 48, 96)


def ema(values, period):
    if not values:
        return []
    alpha = 2.0 / (period + 1.0)
    out = [float(values[0])]
    for value in values[1:]:
        out.append(alpha * float(value) + (1.0 - alpha) * out[-1])
    return out


def rsi(values, period=14):
    if len(values) <= period:
        return 50.0
    changes = [float(b) - float(a) for a, b in zip(values[:-1], values[1:])]
    gain = sum(max(x, 0.0) for x in changes[:period]) / period
    loss = sum(max(-x, 0.0) for x in changes[:period]) / period
    for change in changes[period:]:
        gain = (gain * (period - 1) + max(change, 0.0)) / period
        loss = (loss * (period - 1) + max(-change, 0.0)) / period
    if loss <= 1e-15:
        return 100.0 if gain > 1e-15 else 50.0
    return 100.0 - 100.0 / (1.0 + gain / loss)


def _closes(rows):
    return [float(row["close"]) for row in rows]


def _direction_at(rows5, rows15, rows1h, rows4h, index, setup_mode="all"):
    """Return a direction from one of three explicit trend-continuation setups.

    Setups share the higher-timeframe regime but use different 5m/15m entries:
    (1) pullback reclaim, (2) momentum continuation, (3) range breakout.
    They are evaluated together on the untouched chronological OOS segment;
    validation thresholds are deliberately unchanged.
    """
    if index < 60 or len(rows15) < 60 or len(rows1h) < 205 or len(rows4h) < 205:
        return None
    c5 = _closes(rows5[:index + 1])
    c15, c1h, c4h = map(_closes, (rows15, rows1h, rows4h))
    if len(c5) < 60:
        return None

    e50_1h, e200_1h = ema(c1h, 50)[-1], ema(c1h, 200)[-1]
    e50_4h, e200_4h = ema(c4h, 50)[-1], ema(c4h, 200)[-1]
    e20_15, e50_15 = ema(c15, 20)[-1], ema(c15, 50)[-1]
    r15 = rsi(c15)
    e20_5 = ema(c5, 20)[-1]
    latest = rows5[index]
    prior = rows5[index - 20:index]
    if len(prior) < 20:
        return None
    avg_volume = sum(float(x.get("volume", 0)) for x in prior) / len(prior)
    volume = float(latest.get("volume", 0))
    p5 = c5[-1]
    p15 = c15[-1]
    prior_high = max(float(x["high"]) for x in prior[-12:])
    prior_low = min(float(x["low"]) for x in prior[-12:])
    volume_ok = avg_volume > 0 and volume >= 0.90 * avg_volume

    bullish_trend = e50_1h > e200_1h and e50_4h > e200_4h
    bearish_trend = e50_1h < e200_1h and e50_4h < e200_4h
    bullish_15m = e20_15 > e50_15 and p15 > e50_15
    bearish_15m = e20_15 < e50_15 and p15 < e50_15

    # Setup 1: pullback/reclaim in the direction of the higher-timeframe trend.
    long_pullback = bullish_trend and bullish_15m and p5 > e20_5 and 42 <= r15 <= 68
    short_pullback = bearish_trend and bearish_15m and p5 < e20_5 and 32 <= r15 <= 58

    # Setup 2: momentum continuation; does not require a fresh range breakout.
    long_momentum = bullish_trend and bullish_15m and 54 <= r15 <= 74 and p5 > c5[-2]
    short_momentum = bearish_trend and bearish_15m and 26 <= r15 <= 46 and p5 < c5[-2]

    # Setup 3: confirmed local breakout, retaining a volume participation check.
    long_breakout = bullish_trend and bullish_15m and p5 > prior_high and volume_ok and r15 < 78
    short_breakout = bearish_trend and bearish_15m and p5 < prior_low and volume_ok and r15 > 22

    allow_pullback = setup_mode in ("all", "pullback")
    allow_momentum = setup_mode in ("all", "momentum")
    allow_breakout = setup_mode in ("all", "breakout")
    if ((allow_pullback and long_pullback) or
        (allow_momentum and long_momentum) or
        (allow_breakout and long_breakout)):
        return "LONG"
    if ((allow_pullback and short_pullback) or
        (allow_momentum and short_momentum) or
        (allow_breakout and short_breakout)):
        return "SHORT"
    return None


def _aligned_index(base_time, rows):
    """Latest higher-timeframe candle whose close time is no later than base_time."""
    selected = -1
    for i, row in enumerate(rows):
        duration = int(row.get("duration_ms", 0) or 0)
        # Candle timestamps are opens; durations are inferred from adjacent rows.
        if i + 1 < len(rows):
            duration = int(rows[i + 1]["time"]) - int(row["time"])
        if int(row["time"]) + max(duration, 1) <= base_time:
            selected = i
        else:
            break
    return selected


def evaluate(candles_by_tf, cost_round_trip=COST_ROUND_TRIP, min_oos_trades=MIN_OOS_TRADES):
    """Chronological 70/30 split; calibrate setup and horizon, then test once OOS."""
    required = ("5m", "15m", "1h", "4h")
    normalized = {}
    for tf in required:
        item = candles_by_tf.get(tf)
        if isinstance(item, dict):
            if item.get("ok") is not True:
                return {"status": "DATA_UNAVAILABLE", "passed": False, "signal": "WAIT", "trades": 0,
                        "reason": f"{tf} Futures candles are not marked healthy."}
            item = item.get("candles")
        if not isinstance(item, list):
            return {"status": "DATA_UNAVAILABLE", "passed": False, "signal": "WAIT", "trades": 0,
                    "reason": f"{tf} Futures candle array is missing."}
        normalized[tf] = item
    rows5 = normalized["5m"]
    rows15, rows1h, rows4h = (normalized[x] for x in ("15m", "1h", "4h"))
    if len(rows5) < 500 or min(len(rows15), len(rows1h), len(rows4h)) < 205:
        return {"status": "INSUFFICIENT_HISTORY", "passed": False, "signal": "WAIT", "trades": 0}
    split = int(len(rows5) * 0.70)
    # Select one of a small, predeclared setup families using only the first
    # 70% of history. The final 30% remains a one-time untouched OOS holdout.
    calibration_start = max(60, int(split * 0.70))
    candidate_modes = ("pullback", "momentum", "breakout", "all")
    candidate_scores = {}
    best_mode = None
    best_horizon = None
    best_key = None

    # Choose setup AND holding horizon using only the first 70% of history.
    # The final 30% is untouched until a single candidate has been selected.
    for mode in candidate_modes:
        candidate_scores[mode] = {}
        for horizon in HORIZONS:
            train_returns = []
            next_train_index = calibration_start
            for i in range(calibration_start, max(calibration_start, split - horizon)):
                if i < next_train_index:
                    continue
                stamp = int(rows5[i]["time"])
                i15 = _aligned_index(stamp, rows15)
                i1h = _aligned_index(stamp, rows1h)
                i4h = _aligned_index(stamp, rows4h)
                if min(i15, i1h, i4h) < 204:
                    continue
                side = _direction_at(
                    rows5, rows15[:i15 + 1], rows1h[:i1h + 1],
                    rows4h[:i4h + 1], i, mode
                )
                if not side:
                    continue
                entry = float(rows5[i]["close"])
                exit_price = float(rows5[i + horizon]["close"])
                if entry <= 0:
                    continue
                move = exit_price / entry - 1.0
                train_returns.append((move if side == "LONG" else -move) - float(cost_round_trip))
                next_train_index = i + horizon

            trades = len(train_returns)
            avg = sum(train_returns) / trades if trades else None
            win_rate = sum(1 for value in train_returns if value > 0) / trades if trades else None
            candidate_scores[mode][str(horizon)] = {
                "calibration_trades": trades,
                "average_net_return_pct": round(avg * 100, 5) if avg is not None else None,
                "net_win_rate_pct": round(win_rate * 100, 2) if win_rate is not None else None
            }
            # A candidate must first demonstrate positive net expectancy in
            # calibration; a negative candidate is never promoted to OOS.
            if trades >= 20 and avg is not None and avg > 0:
                key = (avg, win_rate, trades)
                if best_key is None or key > best_key:
                    best_key, best_mode, best_horizon = key, mode, horizon

    if best_mode is None:
        return {
            "status": "NO_PROFITABLE_CALIBRATION_CANDIDATE", "passed": False,
            "signal": "WAIT", "oos_trades": 0,
            "calibration_candidates": candidate_scores,
            "reason": "No setup and holding-horizon combination achieved at least 20 non-overlapping calibration trades with positive net expectancy after costs."
        }

    outcomes = []
    next_available_index = max(60, split)
    for i in range(max(60, split), len(rows5) - best_horizon):
        # Do not count overlapping positions as independent trades.
        if i < next_available_index:
            continue
        stamp = int(rows5[i]["time"])
        i15 = _aligned_index(stamp, rows15)
        i1h = _aligned_index(stamp, rows1h)
        i4h = _aligned_index(stamp, rows4h)
        if min(i15, i1h, i4h) < 204:
            continue
        side = _direction_at(
            rows5, rows15[:i15 + 1], rows1h[:i1h + 1],
            rows4h[:i4h + 1], i, best_mode
        )
        if not side:
            continue
        entry = float(rows5[i]["close"])
        exit_price = float(rows5[i + best_horizon]["close"])
        if entry <= 0:
            continue
        gross = exit_price / entry - 1.0
        net = (gross if side == "LONG" else -gross) - float(cost_round_trip)
        outcomes.append(net)
        next_available_index = i + best_horizon

    count = len(outcomes)
    avg_net = sum(outcomes) / count if count else None
    wins = sum(1 for value in outcomes if value > 0)
    win_rate = wins / count if count else None
    passed = count >= int(min_oos_trades) and avg_net is not None and avg_net > 0 and win_rate >= 0.50
    # Current live candidate is evaluated separately below, after the OOS gate.
    current = None
    i = len(rows5) - 1
    if passed and i >= 60:
        stamp = int(rows5[i]["time"])
        i15 = _aligned_index(stamp, rows15)
        i1h = _aligned_index(stamp, rows1h)
        i4h = _aligned_index(stamp, rows4h)
        if min(i15, i1h, i4h) >= 204:
            current = _direction_at(rows5, rows15[:i15 + 1], rows1h[:i1h + 1], rows4h[:i4h + 1], i, best_mode)
    return {
        "status": "VALIDATED" if passed else "NOT_VALIDATED",
        "passed": passed,
        "signal": current or "WAIT",
        "oos_trades": count,
        "minimum_oos_trades": int(min_oos_trades),
        "average_net_return_pct": round(avg_net * 100, 5) if avg_net is not None else None,
        "net_win_rate_pct": round(win_rate * 100, 2) if win_rate is not None else None,
        "round_trip_cost_pct": round(float(cost_round_trip) * 100, 4),
        "holding_horizon_5m_candles": best_horizon,
        "validation_split": "chronological_last_30_percent_untouched",
        "selected_setup_mode": best_mode,
        "selected_horizon_5m_candles": best_horizon,
        "training_calibration_candidates": candidate_scores,
        "training_calibration_window": "first_70_percent_only; inner calibration tail; no final-holdout tuning",
        "note": "No directional candidate is emitted unless out-of-sample trade count, net expectancy and win-rate gates all pass."
    }
