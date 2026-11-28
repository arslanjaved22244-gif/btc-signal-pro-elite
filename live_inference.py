#!/usr/bin/env python3
"""Refresh the trained BTC ensemble against the newest live Futures candles.

This script performs inference only. It does not retrain, place orders, or
weaken the historical validation gate.
"""
import importlib.util
import json
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
BUNDLE_FILE = ROOT / "ai_model_bundle.json"
MARKET_FILE = ROOT / "market_data.json"
OUTPUT_FILE = ROOT / "ai_result.json"
TIMEFRAMES = ("5m", "15m", "1h", "4h", "1d")


def validate_feature_schema(bundle, expected_version):
    """Reject model weights trained against a different feature layout."""
    actual_version = bundle.get("feature_version")
    if actual_version != expected_version:
        raise RuntimeError(
            "LIVE INFERENCE BLOCKED: model bundle feature schema mismatch; "
            f"expected {expected_version}, received {actual_version!r}. Retrain the model bundle."
        )
    return True


def authorize_candidate(candidate, validation):
    """Never turn fresh data into a validation pass."""
    return candidate if validation.get("passed") is True and candidate in ("LONG", "SHORT", "WAIT") else "WAIT"


def load_json(path):
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def load_model_module():
    path = ROOT / "ai_model.py" / "ai_model.py"
    spec = importlib.util.spec_from_file_location("btc_ai_model", path)
    if spec is None or spec.loader is None:
        raise RuntimeError("Could not load the AI feature/inference module.")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def main():
    bundle = load_json(BUNDLE_FILE)
    market = load_json(MARKET_FILE)
    quality = market.get("data_quality", {})
    if quality.get("futures_only") is not True or quality.get("core_timeframes_ok") is not True:
        raise RuntimeError("LIVE INFERENCE BLOCKED: current market snapshot is not verified core-timeframe Futures data.")

    candles = {}
    for timeframe in TIMEFRAMES:
        item = market.get("timeframes", {}).get(timeframe, {})
        rows = item.get("candles", [])
        if not item.get("ok") or len(rows) < 205:
            raise RuntimeError(f"LIVE INFERENCE BLOCKED: insufficient or unavailable {timeframe} Futures candles.")
        candles[timeframe] = rows

    latest_5m = candles["5m"][-1]
    now_ms = int(time.time() * 1000)
    candle_age_ms = now_ms - int(latest_5m["time"]) - 5 * 60_000
    if candle_age_ms < -60_000 or candle_age_ms > 10 * 60_000:
        raise RuntimeError(f"LIVE INFERENCE BLOCKED: latest completed 5m candle age is {candle_age_ms / 60_000:.1f} minutes.")

    module = load_model_module()
    validate_feature_schema(bundle, module.FEATURE_VERSION)
    prepared = {timeframe: module.precompute_candle_features(rows) for timeframe, rows in candles.items()}
    latest_features = module.combined_features(candles, len(candles["5m"]) - 1, prepared)
    if latest_features is None:
        raise RuntimeError("LIVE INFERENCE BLOCKED: could not build complete multi-timeframe features.")

    probabilities = module.predict_ensemble(bundle["ensemble"], latest_features)
    wait_threshold = float(bundle.get("wait_probability_threshold", 0.30))
    action = module.predict_actionable_class(probabilities, wait_threshold)
    candidate = module.CLASSES[action]
    validation = bundle.get("validation_gate", {})
    # Historical model validation remains mandatory. Fresh data fixes stale
    # inference; it does not turn weak out-of-sample performance into a PASS.
    signal = authorize_candidate(candidate, validation)

    market_type = str(market.get("market_type") or "")
    exchange = str(market.get("exchange") or ("Binance" if "BINANCE" in market_type else "Bybit" if "BYBIT" in market_type else "OKX" if "OKX" in market_type else "Unknown Futures venue"))
    live_source = exchange + " live perpetual Futures inference"
    try:
        prior = load_json(OUTPUT_FILE)
    except (OSError, ValueError):
        prior = {}

    prior.update({
        "system": "BTC Signal Pro Elite Advanced ML",
        "model_version": bundle.get("model_version", "4.7-live-inference-bundle"),
        "signal": signal,
        "raw_live_candidate": candidate,
        "class_scores": {name: round(float(probabilities[index]) * 100, 2)
                         for index, name in enumerate(module.CLASSES)},
        "confidence_score": round(max(probabilities) * 100, 2),
        "confidence_margin": round((sorted(probabilities, reverse=True)[0] -
                                    sorted(probabilities, reverse=True)[1]) * 100, 2),
        "wait_probability_threshold": wait_threshold,
        "data_source": live_source,
        "data_source_by_timeframe": {tf: live_source for tf in TIMEFRAMES},
        "training_data_source": bundle.get("training_data_source"),
        "training_data_source_by_timeframe": bundle.get("training_data_source_by_timeframe", {}),
        "symbol": "BTC/USDT",
        "last_price": float(latest_5m["close"]),
        "last_candle_time": int(latest_5m["time"]),
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "data_freshness": {
            "status": "FRESH",
            "latest_5m_candle_age_minutes": round(max(0, candle_age_ms) / 60_000, 2),
            "latest_5m_candle_time": datetime.fromtimestamp(int(latest_5m["time"]) / 1000, timezone.utc).isoformat(),
            "source_by_timeframe": {tf: live_source for tf in TIMEFRAMES},
            "max_allowed_age_minutes": 10
        },
        "validation_gate": validation,
        "walk_forward_metrics": bundle.get("walk_forward_metrics", {}),
        "live_inference": {
            "status": "UPDATED",
            "trained_at": bundle.get("trained_at"),
            "live_market_generated_at": market.get("generated_at"),
            "live_exchange": exchange,
            "market_type": market_type,
            "fresh_inference": True,
            "historical_validation_passed": validation.get("passed") is True,
            "authorization_note": "Fresh inference is not a validation pass. Directional output remains WAIT until historical out-of-sample and profitability gates pass."
        },
        "execution": "MANUAL_ONLY_NO_ORDERS"
    })
    OUTPUT_FILE.write_text(json.dumps(prior, indent=2), encoding="utf-8")
    print(json.dumps({
        "status": "UPDATED",
        "signal": signal,
        "raw_candidate": candidate,
        "confidence": prior["confidence_score"],
        "live_exchange": exchange,
        "historical_validation_passed": validation.get("passed") is True,
        "last_candle_time": prior["last_candle_time"]
    }, indent=2))


if __name__ == "__main__":
    main()
