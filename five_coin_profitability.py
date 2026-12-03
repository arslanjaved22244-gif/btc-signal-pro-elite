#!/usr/bin/env python3
"""Five-symbol, 15m-only fee-aware walk-forward profitability research.

Uses a fixed, pre-registered strategy configuration per symbol. No parameter
search is performed on unseen folds. Research only; never authorizes orders.
"""
import json
from pathlib import Path
from datetime import datetime, timezone

from profitability_upgrade import research

SYMBOLS = ("BTCUSDT", "ETHUSDT", "BNBUSDT", "SOLUSDT", "XRPUSDT")
TIMEFRAME = "15m"
PARAMS = {
    "fee_bps": 5.0,
    "spread_bps": 1.0,
    "slippage_bps": 2.0,
    "funding_bps_per_8h": 1.0,
    "delay_bps": 0.5,
    "bar_minutes": 15,
    "stop_atr": 1.5,
    "trail_atr": 2.0,
    "reward_risk": 1.8,
    "max_hold_bars": 24,
    "daily_loss_limit_pct": 3.0,
    "max_consecutive_losses": 4,
    "drawdown_reduce_pct": 8.0,
}


def build_report(market):
    quality = market.get("data_quality", {})
    symbol_data = market.get("symbols", {})
    reports, errors = {}, {}
    for symbol in SYMBOLS:
        item = symbol_data.get(symbol, {})
        if "FUTURES" not in str(item.get("market_type", "")).upper():
            errors[symbol] = "Missing or non-Futures symbol data"
            continue
        frame = item.get("timeframes", {}).get(TIMEFRAME, {})
        candles = frame.get("candles", [])
        if frame.get("ok") is not True:
            errors[symbol] = "15m Futures history is not marked complete"
            continue
        try:
            result = research(candles, dict(PARAMS))
            reports[symbol] = {
                "status": result["status"],
                "authorization": result["authorization"],
                "data_timeframe": TIMEFRAME,
                "candle_source": item.get("candle_source", "UNKNOWN"),
                "candles": len(candles),
                "cost_assumptions": result["cost_assumptions"],
                "gate": result["gate"],
                "folds": result["folds"],
                "strategy_selection_experiment": result["strategy_selection_experiment"],
                "regime_classifier_experiment": result["regime_classifier_experiment"],
                "validation_design": result["validation_design"],
                "warning": result["warning"],
            }
        except Exception as exc:
            errors[symbol] = f"{type(exc).__name__}: {str(exc)[:240]}"
    all_present = len(reports) == len(SYMBOLS) and not errors
    all_pass = (
        all_present
        and quality.get("history_coverage_ok") is True
        and all(x["status"] == "PASS_RESEARCH_GATE" for x in reports.values())
    )
    selected_modes = {
        symbol: report.get("strategy_selection_experiment", {}).get("selected_strategy_mode")
        for symbol, report in reports.items()
    }
    htf_selected_symbols = [symbol for symbol, mode in selected_modes.items() if mode == "htf_trend"]
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "engine": "Five-Coin 15m Fee-Aware Walk-Forward Research",
        "status": "PASS_RESEARCH_GATE" if all_pass else ("FAIL_RESEARCH_GATE" if all_present else "INCOMPLETE_DATA"),
        "authorization": "RESEARCH_ONLY_NOT_A_LIVE_SIGNAL",
        "market_type": "BINANCE_USDM_FUTURES",
        "strategy_timeframe": TIMEFRAME,
        "higher_timeframes_used_as_strategy_inputs": bool(htf_selected_symbols),
        "higher_timeframes_selected_by_symbol": selected_modes,
        "higher_timeframe_selected_symbols": htf_selected_symbols,
        "higher_timeframe_policy":"HTF trend candidates use only completed UTC 4H (16 contiguous 15m bars) and 1D (96 contiguous 15m bars); the summary flag is true only when an HTF strategy is actually selected.",
        "required_symbols": list(SYMBOLS),
        "data_quality_status": quality.get("status", "UNKNOWN"),
        "historical_coverage_ok": quality.get("history_coverage_ok") is True,
        "all_five_symbols_present": all_present,
        "all_five_symbols_passed": all_pass,
        "cost_assumptions": PARAMS,
        "symbol_reports": reports,
        "errors": errors,
        "note": "This is a historical research gate, not live freshness, a calibrated probability, or a profit guarantee. No orders are placed."
    }


def main():
    market = json.loads(Path("market_data.json").read_text(encoding="utf-8"))
    report = build_report(market)
    Path("five_coin_profitability_report.json").write_text(
        json.dumps(report, indent=2), encoding="utf-8"
    )
    print(json.dumps({
        "status": report["status"],
        "symbols": {k: v["status"] for k, v in report["symbol_reports"].items()},
        "errors": report["errors"]
    }, indent=2))
    # Research is informational only. Incomplete or failed research must never
    # block the independent live-signal pipeline or snapshot publication.


if __name__ == "__main__":
    main()
