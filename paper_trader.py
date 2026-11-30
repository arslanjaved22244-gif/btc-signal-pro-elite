#!/usr/bin/env python3
"""Signal-only paper trader plus non-actionable shadow forecast evaluation."""
import json
from datetime import datetime, timezone

MARKET = "market_data.json"
SIGNAL = "signal_result.json"
AI = "ai_result.json"
OUT = "paper_trading.json"
ROUND_TRIP_COST_PCT = 0.14
HORIZON_BARS = 1  # 1 x 15m = 15 minutes
TRADE_STATUSES = ("WIN", "LOSS", "BREAKEVEN")

MAX_CROSS_VENUE_BASIS_PCT = 0.25
MAX_CROSS_VENUE_CANDLE_SKEW_MINUTES = 15


def assess_venue_alignment(ai, market, market_price, market_candle_time):
    """Require exact 15m Futures venue, price and candle-time alignment for shadow scoring."""
    ai_source = str(ai.get("data_source", ""))
    ai_tf_source = str(ai.get("data_source_by_timeframe", {}).get("15m") or "")
    exchange = str(market.get("exchange", ""))
    ai_source_lower = ai_tf_source.lower()
    market_text = (exchange + " " + str(market.get("market_type", "")) + " " +
                   str(market.get("source", ""))).lower()
    same_venue = bool(exchange) and exchange.lower() in ai_source_lower
    ai_is_futures = (
        "futures" in ai_source_lower and "spot" not in ai_source_lower
        and ai.get("base_interval") == "15m"
        and set(ai.get("feature_timeframes", [])) == {"15m", "4h", "1d"}
    )
    market_is_futures = market.get("data_quality", {}).get("futures_only") is True
    if not (ai_is_futures and market_is_futures):
        return {"compatible": False, "type": "BLOCKED",
                "reason": "Both AI 15m input and evaluation feed must be verified perpetual Futures."}
    ai_symbol = str(ai.get("symbol", "BTC/USDT")).upper().replace("/", "").replace("-", "")
    market_symbol = str(market.get("symbol", "BTCUSDT")).upper().replace("/", "").replace("-", "")
    if "BTC" not in ai_symbol or "USDT" not in ai_symbol or "BTC" not in market_symbol or "USDT" not in market_symbol:
        return {"compatible": False, "type": "BLOCKED",
                "reason": "Shadow scoring is restricted to BTC/USDT perpetual Futures."}
    try:
        ai_price = float(ai.get("last_price"))
        market_price = float(market_price)
        ai_time = int(ai.get("last_candle_time"))
        market_time = int(market_candle_time)
        if min(ai_price, market_price) <= 0 or min(ai_time, market_time) <= 0:
            raise ValueError("missing price or candle timestamp")
        basis_pct = abs(ai_price / market_price - 1.0) * 100.0
        skew_minutes = abs(ai_time - market_time) / 60000.0
    except (TypeError, ValueError):
        return {"compatible": False, "type": "BLOCKED",
                "reason": "Shadow scoring requires valid AI and market prices plus 15m candle timestamps."}
    compatible = (basis_pct <= MAX_CROSS_VENUE_BASIS_PCT and
                  skew_minutes <= MAX_CROSS_VENUE_CANDLE_SKEW_MINUTES)
    return {
        "compatible": compatible,
        "type": ("SAME_VENUE" if same_venue else "CROSS_VENUE_FUTURES") if compatible else "BLOCKED",
        "ai_venue": ai_tf_source, "market_venue": exchange or market_text[:80],
        "basis_pct": round(basis_pct, 5),
        "candle_skew_minutes": round(skew_minutes, 2),
        "max_basis_pct": MAX_CROSS_VENUE_BASIS_PCT,
        "max_candle_skew_minutes": MAX_CROSS_VENUE_CANDLE_SKEW_MINUTES,
        "reason": ("Same-venue or cross-venue BTC perpetual prices and 15m candle times are aligned."
                   if compatible else "Perpetual price basis or 15m candle-time skew exceeds the safety tolerance.")
    }


def load(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def resolve_records(records, candles, source, key, direction_key):
    by_time = {int(c.get("time", 0)): c for c in candles}
    times = sorted(by_time)
    for item in records:
        if item.get("status") != "PENDING":
            continue
        if item.get("exchange") != source:
            item["status"] = "UNRESOLVED_SOURCE_SWITCH"
            item["resolution_note"] = "Venue changed before the 15m outcome; excluded from results."
            continue
        try:
            pos = times.index(int(item["entry_candle_time"]))
        except (ValueError, KeyError):
            continue
        exit_pos = pos + HORIZON_BARS
        if exit_pos >= len(times):
            continue
        exit_price = float(by_time[times[exit_pos]]["close"])
        entry = float(item["entry"])
        direction = 1 if item[direction_key] == "LONG" else -1
        gross = (exit_price - entry) / entry * 100 * direction
        net = gross - ROUND_TRIP_COST_PCT
        item.update({
            "exit": exit_price, "exit_candle_time": times[exit_pos],
            "gross_return_pct": round(gross, 5), "net_return_pct": round(net, 5),
            "status": "WIN" if net > 0 else "LOSS" if net < 0 else "BREAKEVEN"
        })


def resolve_shadow_classifications(records, candles, source):
    """Score every fresh LONG/SHORT/WAIT forecast against its 15m class label."""
    by_time = {int(item.get("time", 0)): item for item in candles}
    times = sorted(by_time)
    for item in records:
        if item.get("classification_status") == "EVALUATED":
            continue
        if item.get("exchange") != source:
            continue
        try:
            entry_time = int(item["entry_candle_time"])
            pos = times.index(entry_time)
            exit_pos = pos + HORIZON_BARS
            if exit_pos >= len(times):
                continue
            entry_candle = by_time[entry_time]
            exit_candle = by_time[times[exit_pos]]
            entry = float(entry_candle["close"])
            exit_price = float(exit_candle["close"])
            if entry <= 0:
                continue
            move = exit_price / entry - 1.0
            # Match ai_model.adaptive_move_threshold using only information
            # available at the forecast candle (14-bar ATR and 0.18% floor).
            start = max(0, pos - 13)
            true_ranges = []
            for index in range(start, pos + 1):
                candle = by_time[times[index]]
                previous_close = float(by_time[times[index - 1]]["close"]) if index > 0 else float(candle["open"])
                true_ranges.append(max(
                    float(candle["high"]) - float(candle["low"]),
                    abs(float(candle["high"]) - previous_close),
                    abs(float(candle["low"]) - previous_close)
                ))
            atr_pct = (sum(true_ranges) / max(1, len(true_ranges))) / entry
            threshold = max(0.0018, atr_pct * 0.20)
            actual = "LONG" if move > threshold else "SHORT" if move < -threshold else "WAIT"
            predicted = item.get("side", "WAIT")
            item.update({
                "classification_status": "EVALUATED",
                "actual_class": actual,
                "classification_correct": predicted == actual,
                "realized_move_pct": round(move * 100.0, 5),
                "label_threshold_pct": round(threshold * 100.0, 5),
                "classification_exit_candle_time": times[exit_pos]
            })
        except (KeyError, TypeError, ValueError, ZeroDivisionError):
            continue


def shadow_classification_metrics(records):
    evaluated = [item for item in records if item.get("classification_status") == "EVALUATED"]
    correct = sum(bool(item.get("classification_correct")) for item in evaluated)
    by_class = {}
    class_counts = {}
    for side in ("SHORT", "WAIT", "LONG"):
        subset = [item for item in evaluated if item.get("actual_class") == side]
        class_counts[side] = len(subset)
        by_class[side] = {
            "actual_samples": len(subset),
            "recall_pct": round(sum(bool(x.get("classification_correct")) for x in subset) / len(subset) * 100.0, 2) if subset else None
        }
    accuracy = round(correct / len(evaluated) * 100.0, 2) if evaluated else None
    baseline = round(max(class_counts.values(), default=0) / len(evaluated) * 100.0, 2) if evaluated else None
    return {
        "evaluated": len(evaluated),
        "correct": correct,
        "accuracy_pct": accuracy,
        "majority_class_baseline_pct": baseline,
        "beats_majority_baseline": accuracy is not None and baseline is not None and accuracy > baseline,
        "class_recall": by_class,
        "note": "Includes LONG, SHORT and WAIT forecasts. Labels use the same 15m volatility-adaptive neutral band as the AI training target."
    }


def performance(records):
    done = [x for x in records if x.get("status") in TRADE_STATUSES]
    wins = sum(x.get("status") == "WIN" for x in done)
    losses = sum(x.get("status") == "LOSS" for x in done)
    equity = peak = 1.0
    max_dd = 0.0
    for item in sorted(done, key=lambda x: x.get("exit_candle_time", 0)):
        equity *= 1 + float(item.get("net_return_pct", 0)) / 100
        peak = max(peak, equity)
        max_dd = max(max_dd, (peak - equity) / peak if peak else 0)
    returns = [float(x.get("net_return_pct", 0)) for x in done]
    directional_hits = sum(float(x.get("gross_return_pct", 0)) > 0 for x in done)
    return {
        "closed": len(done), "wins": wins, "losses": losses,
        "win_rate_pct": round(wins / len(done) * 100, 2) if done else None,
        "gross_directional_accuracy_pct": round(directional_hits / len(done) * 100, 2) if done else None,
        "net_return_pct_compounded": round((equity - 1) * 100, 4),
        "average_net_return_pct": round(sum(returns) / len(returns), 5) if returns else None,
        "max_drawdown_pct": round(max_dd * 100, 4)
    }


def run():
    market = load(MARKET, {})
    signal = load(SIGNAL, {})
    ai = load(AI, {})
    tf = market.get("timeframes", {}).get("15m", {})
    candles = tf.get("candles", [])
    source = market.get("exchange", "unknown")
    quality = market.get("data_quality", {})
    state = load(OUT, {})
    records = state.get("records", [])
    shadow = state.get("shadow_forecasts", [])

    if (not quality.get("futures_only") or not quality.get("core_timeframes_ok")
            or quality.get("status") != "HEALTHY" or not candles):
        state.update({
            "updated_at": datetime.now(timezone.utc).isoformat(),
            "status": "PAUSED_BAD_OR_MISSING_FUTURES_DATA",
            "warning": "Paper tracker only accepts verified Futures candles."
        })
        with open(OUT, "w", encoding="utf-8") as f:
            json.dump(state, f, indent=2)
        return state

    # The market publisher supplies completed candles only.
    closed = candles
    last = closed[-1]
    stamp = int(last.get("time", 0))
    price = float(last["close"])
    side = signal.get("signal", "WAIT")
    if side not in ("LONG", "SHORT", "WAIT"):
        side = "WAIT"

    if not any(x.get("entry_candle_time") == stamp for x in records):
        records.append({
            "entry_candle_time": stamp,
            "recorded_at": datetime.now(timezone.utc).isoformat(),
            "exchange": source, "side": side, "entry": price,
            "status": "PENDING" if side in ("LONG", "SHORT") else "ABSTAINED",
            "exit": None, "gross_return_pct": None, "net_return_pct": None
        })

    # Shadow evaluation records the raw ML direction even when the safety gate
    # blocks live signals. These records are research-only and never authorize trades.
    ai_source = str(ai.get("data_source", ""))
    ai_tf_source = str(ai.get("data_source_by_timeframe", {}).get("15m", ""))
    ai_generated_at = str(ai.get("generated_at", ""))
    ai_is_fresh = False
    try:
        parsed_ai_time = datetime.fromisoformat(ai_generated_at.replace("Z", "+00:00"))
        if parsed_ai_time.tzinfo is None:
            parsed_ai_time = parsed_ai_time.replace(tzinfo=timezone.utc)
        age_seconds = (datetime.now(timezone.utc) - parsed_ai_time.astimezone(timezone.utc)).total_seconds()
        ai_is_fresh = -60 <= age_seconds <= 600
    except (TypeError, ValueError):
        pass
    venue_alignment = assess_venue_alignment(ai, market, price, stamp)
    model_scores = ai.get("class_scores", {})
    directional_scores = {
        "LONG": float(model_scores.get("LONG", 0) or 0),
        "SHORT": float(model_scores.get("SHORT", 0) or 0)
    }
    raw_side = max(directional_scores, key=directional_scores.get) if directional_scores else "WAIT"
    wait_score = float(model_scores.get("WAIT", 0) or 0)
    if not venue_alignment.get("compatible") or not ai_source or max(directional_scores.values(), default=0) <= wait_score:
        raw_side = "WAIT"
    # Do not score the same model output repeatedly on successive market snapshots.
    # Only record a fresh, timestamped model generation once.
    already_recorded_model = bool(ai_generated_at) and any(
        x.get("model_generated_at") == ai_generated_at for x in shadow
    )
    if ai_is_fresh and not already_recorded_model and not any(x.get("entry_candle_time") == stamp for x in shadow):
        shadow.append({
            "entry_candle_time": stamp,
            "model_generated_at": ai_generated_at,
            "recorded_at": datetime.now(timezone.utc).isoformat(),
            "exchange": source, "side": raw_side, "entry": price,
            "status": "PENDING" if raw_side in ("LONG", "SHORT") else "ABSTAINED",
            "actionable": False,
            "validation_gate_passed": ai.get("validation_gate", {}).get("passed") is True,
            "model_version": ai.get("model_version"),
            "model_source": ai_source,
            "venue_alignment": venue_alignment,
            "note": "Shadow-only raw ML forecast. Not a trading signal; validation gate may have failed. Cross-venue records are accepted only when both perpetual Futures feeds pass price-basis and candle-time checks."
        })

    resolve_records(records, closed, source, "records", "side")
    resolve_records(shadow, closed, source, "shadow_forecasts", "side")
    resolve_shadow_classifications(shadow, closed, source)
    records = records[-2000:]
    shadow = shadow[-2000:]

    stats = performance(records)
    shadow_stats = performance(shadow)
    shadow_classification = shadow_classification_metrics(shadow)
    pending = sum(x.get("status") == "PENDING" for x in records)
    abstained = sum(x.get("status") == "ABSTAINED" for x in records)
    shadow_pending = sum(x.get("status") == "PENDING" for x in shadow)
    shadow_abstained = sum(x.get("status") == "ABSTAINED" for x in shadow)
    result = {
        "status": "ACTIVE", "mode": "PAPER_ONLY_NO_ORDERS",
        "source": source + " public Futures 15m candles",
        "horizon_minutes": 15, "estimated_round_trip_cost_pct": ROUND_TRIP_COST_PCT,
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "current_signal": side, "current_signal_reason": signal.get("reason"),
        "closed_trades": stats["closed"], "pending_trades": pending,
        "wait_abstentions": abstained, "wins": stats["wins"], "losses": stats["losses"],
        "win_rate_pct": stats["win_rate_pct"],
        "net_return_pct_compounded": stats["net_return_pct_compounded"],
        "max_drawdown_pct": stats["max_drawdown_pct"],
        "shadow_evaluation": {
            "mode": "NON_ACTIONABLE_RAW_MODEL_FORECASTS",
            "closed_forecasts": shadow_classification["evaluated"],
            "evaluated_forecasts": shadow_classification["evaluated"],
            "classification_accuracy_pct": shadow_classification["accuracy_pct"],
            "classification_correct": shadow_classification["correct"],
            "majority_class_baseline_pct": shadow_classification["majority_class_baseline_pct"],
            "beats_majority_baseline": shadow_classification["beats_majority_baseline"],
            "class_recall": shadow_classification["class_recall"],
            "pending_forecasts": shadow_pending,
            "abstentions": shadow_abstained,
            "wins": shadow_stats["wins"], "losses": shadow_stats["losses"],
            "directional_accuracy_pct": shadow_stats["gross_directional_accuracy_pct"],
            "classification_note": shadow_classification["note"],
            "net_win_rate_pct": shadow_stats["win_rate_pct"],
            "average_net_return_pct": shadow_stats["average_net_return_pct"],
            "net_return_pct_compounded": shadow_stats["net_return_pct_compounded"],
            "validation_gate_passed_now": ai.get("validation_gate", {}).get("passed") is True,
            "latest_model_timestamp": ai_generated_at or None,
            "latest_model_fresh": ai_is_fresh,
            "latest_venue_alignment": venue_alignment,
            "note": "Research-only forecast tracking. Each fresh model generation is counted once; same-venue Futures or cross-venue Futures with <=0.25% price basis and <=15-minute candle skew may be scored. Spot, stale, mismatched or unaligned feeds are abstentions. Forecasts never authorize trades."
        },
        "limitations": "15m fixed-close simulation only. Estimated 0.14% round-trip costs; no stop/target, funding, liquidation, intrabar fills or live order execution. Shadow forecasts are non-actionable. Historical results are not predictive.",
        "records": records,
        "shadow_forecasts": shadow
    }
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(result, f, indent=2)
    print(json.dumps({
        "status": result["status"], "closed_trades": result["closed_trades"],
        "wait_abstentions": result["wait_abstentions"],
        "shadow_closed": shadow_stats["closed"], "shadow_pending": shadow_pending,
        "shadow_abstentions": shadow_abstained
    }, indent=2))
    return result


if __name__ == "__main__":
    run()
