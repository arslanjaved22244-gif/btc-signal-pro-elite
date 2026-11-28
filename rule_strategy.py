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


def _direction_at(rows5, rows15, rows1h, rows4h, index, setup_mode="pullback"):
    """Trend-aligned 5m EMA20 reclaim with 15m momentum confirmation."""
    if index < 60 or len(rows15) < 60 or len(rows1h) < 205 or len(rows4h) < 205:
        return None
    c5 = _closes(rows5[:index + 1])
    c15, c1h, c4h = map(_closes, (rows15, rows1h, rows4h))
    if len(c5) < 60:
        return None
    e50_1h, e200_1h = ema(c1h, 50)[-1], ema(c1h, 200)[-1]
    e50_4h, e200_4h = ema(c4h, 50)[-1], ema(c4h, 200)[-1]
    e20_15, e50_15 = ema(c15, 20)[-1], ema(c15, 50)[-1]
    e20_5_series = ema(c5, 20)
    e20_5 = e20_5_series[-1]
    prev_close, price = c5[-2], c5[-1]
    r15 = rsi(c15)
    candle = rows5[index]
    prior = rows5[index - 20:index]
    avg_volume = sum(float(x.get("volume", 0)) for x in prior) / max(len(prior), 1)
    volume = float(candle.get("volume", 0))
    volume_ok = avg_volume <= 0 or volume >= 0.80 * avg_volume
    bull = e50_1h > e200_1h and e50_4h > e200_4h and e20_15 > e50_15 and c15[-1] > e50_15
    bear = e50_1h < e200_1h and e50_4h < e200_4h and e20_15 < e50_15 and c15[-1] < e50_15
    # Reclaim/continuation requires a fresh move back through EMA20 and a
    # directional close; RSI extremes are excluded to avoid chasing extensions.
    if bull and price > e20_5 and price > prev_close and 48 <= r15 <= 68 and volume_ok:
        return "LONG"
    if bear and price < e20_5 and price < prev_close and 32 <= r15 <= 52 and volume_ok:
        return "SHORT"
    return None


def _aligned_index(base_time, rows):
    """Latest higher-timeframe candle whose close time is no later than base_time."""
    selected = -1
    for i, row in enumerate(rows):
        duration = int(row.get("duration_ms", 0) or 0)
        if i + 1 < len(rows):
            duration = int(rows[i + 1]["time"]) - int(row["time"])
        if int(row["time"]) + max(duration, 1) <= base_time:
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


def _signals(rows5, rows15, rows1h, rows4h, start, end):
    """Yield (index, side) using only higher-timeframe candles closed at entry."""
    for i in range(max(60, start), min(end, len(rows5))):
        stamp = int(rows5[i]["time"])
        i15, i1h, i4h = (_aligned_index(stamp, rows) for rows in (rows15, rows1h, rows4h))
        if min(i15, i1h, i4h) < 204:
            continue
        side = _direction_at(rows5, rows15[:i15 + 1], rows1h[:i1h + 1], rows4h[:i4h + 1], i)
        if side:
            yield i, side


def _backtest(rows5, rows15, rows1h, rows4h, start, end, cost):
    outcomes = []
    next_entry = start
    for index, side in _signals(rows5, rows15, rows1h, rows4h, start, end):
        if index < next_entry or index + 1 >= len(rows5):
            continue
        result = _trade_return(rows5, index, side, cost)
        if result is None:
            continue
        outcomes.append(result)
        next_entry = min(len(rows5), index + MAX_HOLD_BARS + 1)
    return outcomes


def evaluate(candles_by_tf, cost_round_trip=COST_ROUND_TRIP, min_oos_trades=MIN_OOS_TRADES):
    """Fixed-rule 70/30 chronological validation; no setup/horizon grid search."""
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
    rows5, rows15, rows1h, rows4h = (normalized[x] for x in required)
    if len(rows5) < 500 or min(len(rows15), len(rows1h), len(rows4h)) < 205:
        return {"status": "INSUFFICIENT_HISTORY", "passed": False, "signal": "WAIT", "trades": 0}
    split = int(len(rows5) * 0.70)
    # Calibration is a fixed-rule sanity check, not a parameter search.
    calibration = _backtest(rows5, rows15, rows1h, rows4h, 60, max(60, split - MAX_HOLD_BARS), cost_round_trip)
    cal_avg = sum(calibration) / len(calibration) if calibration else None
    if len(calibration) < MIN_CALIBRATION_TRADES or cal_avg is None or cal_avg <= 0:
        return {
            "status": "NO_PROFITABLE_CALIBRATION", "passed": False, "signal": "WAIT",
            "calibration_trades": len(calibration),
            "calibration_average_net_return_pct": round(cal_avg * 100, 5) if cal_avg is not None else None,
            "reason": "Fixed trend-pullback rules did not show positive net expectancy on the calibration segment."
        }
    # Purge one maximum holding period between calibration and OOS to prevent overlap.
    oos_start = split + MAX_HOLD_BARS
    outcomes = _backtest(rows5, rows15, rows1h, rows4h, oos_start,
                         max(oos_start, len(rows5) - MAX_HOLD_BARS), cost_round_trip)
    count = len(outcomes)
    avg_net = sum(outcomes) / count if count else None
    win_rate = sum(1 for x in outcomes if x > 0) / count if count else None
    passed = (count >= int(min_oos_trades) and avg_net is not None
              and avg_net > 0 and win_rate is not None and win_rate >= 0.50)
    current = None
    if passed:
        current = next((side for index, side in _signals(
            rows5, rows15, rows1h, rows4h, len(rows5) - 1, len(rows5)
        )), None)
    return {
        "status": "VALIDATED" if passed else "NOT_VALIDATED",
        "passed": passed, "signal": current or "WAIT",
        "calibration_trades": len(calibration),
        "calibration_average_net_return_pct": round(cal_avg * 100, 5),
        "oos_trades": count, "minimum_oos_trades": int(min_oos_trades),
        "average_net_return_pct": round(avg_net * 100, 5) if avg_net is not None else None,
        "net_win_rate_pct": round(win_rate * 100, 2) if win_rate is not None else None,
        "round_trip_cost_pct": round(float(cost_round_trip) * 100, 4),
        "stop_loss_atr_multiple": STOP_ATR, "take_profit_r_multiple": TARGET_R,
        "maximum_holding_5m_candles": MAX_HOLD_BARS,
        "validation_split": "chronological_last_30_percent_untouched_with_48_bar_purge",
        "strategy": "MULTI_TIMEFRAME_TREND_PULLBACK_EMA20_RECLAIM_ATR_EXIT",
        "note": "No directional signal unless calibration and untouched OOS trade-count, net-expectancy and win-rate gates pass."
    }
