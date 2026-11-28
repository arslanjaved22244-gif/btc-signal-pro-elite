#!/usr/bin/env python3
"""Cost-aware BTC Futures trend-pullback strategy with chronological OOS authorization.

Signal-only: this module never places orders. Fixed rules are intentionally not
optimized across many parameter combinations; the final 30% is a one-time OOS test.
"""
from __future__ import annotations

COST_ROUND_TRIP = 0.0014
MIN_OOS_TRADES = 30
ATR_PERIOD = 14
STOP_ATR = 1.2
TARGET_R = 1.8
MAX_HOLD_BARS = 48
MIN_CALIBRATION_TRADES = 20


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


def atr(rows, period=ATR_PERIOD):
    if len(rows) < period + 1:
        return None
    ranges = []
    for prev, cur in zip(rows[:-1], rows[1:]):
        ranges.append(max(float(cur["high"]) - float(cur["low"]),
                          abs(float(cur["high"]) - float(prev["close"])),
                          abs(float(cur["low"]) - float(prev["close"]))))
    value = sum(ranges[-period:]) / period
    return value if value > 0 else None


def _closes(rows):
    return [float(row["close"]) for row in rows]


def _direction_at(rows5, rows15, rows1h, rows4h, index, setup_mode="breakout"):
    """Multi-timeframe trend + 5m Donchian breakout with volume confirmation."""
    lookback = 20
    if index < lookback + 1 or len(rows15) < 60 or len(rows1h) < 205 or len(rows4h) < 205:
        return None
    c5 = _closes(rows5[:index + 1])
    c15, c1h, c4h = map(_closes, (rows15, rows1h, rows4h))
    e50_1h, e200_1h = ema(c1h, 50)[-1], ema(c1h, 200)[-1]
    e50_4h, e200_4h = ema(c4h, 50)[-1], ema(c4h, 200)[-1]
    e20_15, e50_15 = ema(c15, 20)[-1], ema(c15, 50)[-1]
    r15 = rsi(c15)
    price = c5[-1]
    previous = rows5[index - lookback:index]
    upper = max(float(row["high"]) for row in previous)
    lower = min(float(row["low"]) for row in previous)
    volumes = [float(row.get("volume", 0)) for row in previous]
    avg_volume = sum(volumes) / len(volumes) if volumes else 0.0
    current_volume = float(rows5[index].get("volume", 0))
    volume_ok = avg_volume <= 0 or current_volume >= 1.20 * avg_volume
    bull = e50_1h > e200_1h and e50_4h > e200_4h and e20_15 > e50_15 and c15[-1] > e50_15
    bear = e50_1h < e200_1h and e50_4h < e200_4h and e20_15 < e50_15 and c15[-1] < e50_15
    # Three fixed, predeclared strategy families. Selection happens on the
    # calibration segment only; the final chronological 30% is evaluated once.
    if setup_mode == "breakout":
        if bull and price > upper and 52 <= r15 <= 72 and volume_ok:
            return "LONG"
        if bear and price < lower and 28 <= r15 <= 48 and volume_ok:
            return "SHORT"
        return None

    if setup_mode == "trend_pullback":
        e20_5, e50_5 = ema(c5, 20), ema(c5, 50)
        if len(e20_5) < 2 or len(e50_5) < 2:
            return None
        prev_close = c5[-2]
        if (bull and e20_5[-1] > e50_5[-1] and prev_close <= e20_5[-2]
                and price > e20_5[-1] and 50 <= r15 <= 68):
            return "LONG"
        if (bear and e20_5[-1] < e50_5[-1] and prev_close >= e20_5[-2]
                and price < e20_5[-1] and 32 <= r15 <= 50):
            return "SHORT"
        return None

    if setup_mode == "mean_reversion":
        flat_1h = abs(e50_1h / e200_1h - 1.0) <= 0.015
        flat_4h = abs(e50_4h / e200_4h - 1.0) <= 0.015
        if not (flat_1h and flat_4h) or len(c5) < 21:
            return None
        recent = c5[-20:]
        mean = sum(recent) / len(recent)
        variance = sum((x - mean) ** 2 for x in recent) / len(recent)
        deviation = variance ** 0.5
        if deviation <= 0:
            return None
        previous_close = c5[-2]
        if price < mean - 1.5 * deviation and price > previous_close and r15 <= 40:
            return "LONG"
        if price > mean + 1.5 * deviation and price < previous_close and r15 >= 60:
            return "SHORT"
        return None

    raise ValueError(f"Unknown strategy family: {setup_mode}")

def _aligned_index(base_time, rows, default_duration_ms=None):
    """Latest higher-timeframe candle proven closed by base_time.

    The last row has no following timestamp from which to infer its duration.
    Never treat a missing duration as 1 ms: use an explicit timeframe duration
    or infer the median interval, and fail closed when neither is available.
    """
    if not rows:
        return -1
    intervals = [
        int(rows[i + 1]["time"]) - int(rows[i]["time"])
        for i in range(len(rows) - 1)
        if int(rows[i + 1]["time"]) > int(rows[i]["time"])
    ]
    inferred = sorted(intervals)[len(intervals) // 2] if intervals else None
    selected = -1
    for i, row in enumerate(rows):
        duration = int(row.get("duration_ms", 0) or 0)
        if duration <= 0 and i + 1 < len(rows):
            duration = int(rows[i + 1]["time"]) - int(row["time"])
        if duration <= 0:
            duration = int(default_duration_ms or inferred or 0)
        if duration <= 0:
            break
        if int(row["time"]) + duration <= base_time:
            selected = i
        else:
            break
    return selected


def _trade_return(rows, entry_index, side, cost_round_trip):
    """ATR stop/target simulation; if both hit in one candle, assume stop first."""
    entry = float(rows[entry_index]["close"])
    initial_atr = atr(rows[max(0, entry_index - 30):entry_index + 1])
    if entry <= 0 or not initial_atr:
        return None
    risk = STOP_ATR * initial_atr
    stop = entry - risk if side == "LONG" else entry + risk
    target = entry + TARGET_R * risk if side == "LONG" else entry - TARGET_R * risk
    last_index = min(len(rows) - 1, entry_index + MAX_HOLD_BARS)
    exit_price = float(rows[last_index]["close"])
    for j in range(entry_index + 1, last_index + 1):
        bar = rows[j]
        high, low = float(bar["high"]), float(bar["low"])
        if side == "LONG":
            stop_hit, target_hit = low <= stop, high >= target
        else:
            stop_hit, target_hit = high >= stop, low <= target
        if stop_hit:  # conservative ordering when both levels trade in one candle
            exit_price = stop
            break
        if target_hit:
            exit_price = target
            break
    gross = exit_price / entry - 1.0
    if side == "SHORT":
        gross = -gross
    return gross - float(cost_round_trip)


def _signals(rows5, rows15, rows1h, rows4h, start, end, setup_mode="breakout"):
    """Yield (index, side) using only higher-timeframe candles closed at entry."""
    for i in range(max(60, start), min(end, len(rows5))):
        stamp = int(rows5[i]["time"])
        i15 = _aligned_index(stamp, rows15, 15 * 60 * 1000)
        i1h = _aligned_index(stamp, rows1h, 60 * 60 * 1000)
        i4h = _aligned_index(stamp, rows4h, 4 * 60 * 60 * 1000)
        if min(i15, i1h, i4h) < 204:
            continue
        side = _direction_at(rows5, rows15[:i15 + 1], rows1h[:i1h + 1], rows4h[:i4h + 1], i, setup_mode)
        if side:
            yield i, side


def _backtest(rows5, rows15, rows1h, rows4h, start, end, cost, setup_mode="breakout"):
    outcomes = []
    next_entry = start
    for index, side in _signals(rows5, rows15, rows1h, rows4h, start, end, setup_mode):
        if index < next_entry or index + 1 >= len(rows5):
            continue
        result = _trade_return(rows5, index, side, cost)
        if result is None:
            continue
        outcomes.append(result)
        next_entry = min(len(rows5), index + MAX_HOLD_BARS + 1)
    return outcomes


def evaluate(candles_by_tf, cost_round_trip=COST_ROUND_TRIP, min_oos_trades=MIN_OOS_TRADES):
    """Calibration-select among fixed strategies; authorize only on untouched OOS."""
    required = ("5m", "15m", "1h", "4h")
    normalized = {}
    for tf in required:
        item = candles_by_tf.get(tf)
        if isinstance(item, dict):
            if item.get("ok") is not True:
                return {"status": "DATA_UNAVAILABLE", "passed": False, "signal": "WAIT",
                        "trades": 0, "reason": f"{tf} Futures candles are not marked healthy."}
            item = item.get("candles")
        if not isinstance(item, list):
            return {"status": "DATA_UNAVAILABLE", "passed": False, "signal": "WAIT",
                    "trades": 0, "reason": f"{tf} Futures candle array is missing."}
        normalized[tf] = item
    rows5, rows15, rows1h, rows4h = (normalized[x] for x in required)
    if len(rows5) < 500 or min(len(rows15), len(rows1h), len(rows4h)) < 205:
        return {"status": "INSUFFICIENT_HISTORY", "passed": False, "signal": "WAIT", "trades": 0}
    split = int(len(rows5) * 0.70)
    calibration_end = max(60, split - MAX_HOLD_BARS)
    families = ("breakout", "trend_pullback", "mean_reversion")
    calibration = {}
    for family in families:
        outcomes = _backtest(rows5, rows15, rows1h, rows4h, 60,
                             calibration_end, cost_round_trip, family)
        avg = sum(outcomes) / len(outcomes) if outcomes else None
        calibration[family] = {
            "trades": len(outcomes),
            "average_net_return_pct": round(avg * 100, 5) if avg is not None else None,
            "eligible": len(outcomes) >= MIN_CALIBRATION_TRADES and avg is not None and avg > 0,
        }
    eligible = [name for name in families if calibration[name]["eligible"]]
    if not eligible:
        return {
            "status": "NO_PROFITABLE_CALIBRATION", "passed": False, "signal": "WAIT",
            "strategy_calibration": calibration,
            "reason": "None of the three predeclared strategy families achieved positive net expectancy with at least 20 calibration trades."
        }
    selected = max(eligible, key=lambda name: calibration[name]["average_net_return_pct"])
    oos_start = split + MAX_HOLD_BARS
    outcomes = _backtest(rows5, rows15, rows1h, rows4h, oos_start,
                         max(oos_start, len(rows5) - MAX_HOLD_BARS),
                         cost_round_trip, selected)
    count = len(outcomes)
    avg_net = sum(outcomes) / count if count else None
    win_rate = sum(1 for x in outcomes if x > 0) / count if count else None
    passed = (count >= int(min_oos_trades) and avg_net is not None
              and avg_net > 0 and win_rate is not None and win_rate >= 0.50)
    current = None
    if passed:
        current = next((side for index, side in _signals(
            rows5, rows15, rows1h, rows4h, len(rows5) - 1, len(rows5), selected
        )), None)
    return {
        "status": "VALIDATED" if passed else "NOT_VALIDATED",
        "passed": passed, "signal": current or "WAIT",
        "selected_strategy": selected,
        "selection_method": "highest positive calibration net expectancy; OOS untouched for selection",
        "strategy_calibration": calibration,
        "oos_trades": count, "minimum_oos_trades": int(min_oos_trades),
        "average_net_return_pct": round(avg_net * 100, 5) if avg_net is not None else None,
        "net_win_rate_pct": round(win_rate * 100, 2) if win_rate is not None else None,
        "round_trip_cost_pct": round(float(cost_round_trip) * 100, 4),
        "stop_loss_atr_multiple": STOP_ATR, "take_profit_r_multiple": TARGET_R,
        "maximum_holding_5m_candles": MAX_HOLD_BARS,
        "validation_split": "chronological_last_30_percent_untouched_with_48_bar_purge",
        "strategy": "CALIBRATION_SELECTED_MULTI_STRATEGY_V1",
        "note": "No directional signal unless the calibration-selected strategy passes untouched OOS trade-count, net-expectancy and win-rate gates."
    }
