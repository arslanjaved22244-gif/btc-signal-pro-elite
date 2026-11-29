#!/usr/bin/env python3
"""Rank public large-trade flow proxies from scanner_results.json.

This is an exchange-trade-size signal, NOT wallet identification or proof of
accumulation. It places no orders and never changes the strategy quality gate.
"""
import json
from datetime import datetime, timezone
from pathlib import Path

INPUT = Path("scanner_results.json")
OUTPUT = Path("whale_flow_report.json")
DOMINANCE_RATIO = 0.20


def classify_flow(flow):
    if not isinstance(flow, dict) or flow.get("status") != "OBSERVED_LARGE_TRADE_PROXY":
        return "DATA_UNAVAILABLE", 0.0
    buy = max(0.0, float(flow.get("large_buy_notional_usdt", 0) or 0))
    sell = max(0.0, float(flow.get("large_sell_notional_usdt", 0) or 0))
    total = buy + sell
    if total <= 0:
        return "NO_LARGE_TRADE_OBSERVED", 0.0
    net = buy - sell
    ratio = net / total
    if ratio >= DOMINANCE_RATIO:
        return "LARGE_BUY_PRESSURE", ratio
    if ratio <= -DOMINANCE_RATIO:
        return "LARGE_SELL_PRESSURE", ratio
    return "MIXED_FLOW", ratio


def build_report(payload):
    ranked = []
    for market, market_data in payload.get("markets", {}).items():
        for item in market_data.get("results", []):
            flow = item.get("large_trade_flow", {})
            label, ratio = classify_flow(flow)
            buy = float(flow.get("large_buy_notional_usdt", 0) or 0) if isinstance(flow, dict) else 0.0
            sell = float(flow.get("large_sell_notional_usdt", 0) or 0) if isinstance(flow, dict) else 0.0
            ranked.append({
                "market": market,
                "symbol": item.get("symbol", "UNKNOWN"),
                "flow_signal": label,
                "net_buy_usdt": round(buy - sell, 2),
                "large_buy_usdt": round(buy, 2),
                "large_sell_usdt": round(sell, 2),
                "buy_dominance_ratio": round(ratio, 4),
                "directional_signal": ("LONG" if label == "LARGE_BUY_PRESSURE" else
                                     "SHORT" if label == "LARGE_SELL_PRESSURE" else "WAIT"),
                "warning": "Large aggressive-trade proxy only; not verified whale identity or proof of accumulation."
            })
    ranked.sort(key=lambda x: (x["flow_signal"] != "LARGE_BUY_PRESSURE",
                               -x["buy_dominance_ratio"], -x["net_buy_usdt"]))
    summary = {
        "pairs_ranked": len(ranked),
        "large_buy_pressure": sum(x["flow_signal"] == "LARGE_BUY_PRESSURE" for x in ranked),
        "large_sell_pressure": sum(x["flow_signal"] == "LARGE_SELL_PRESSURE" for x in ranked),
        "mixed_flow": sum(x["flow_signal"] == "MIXED_FLOW" for x in ranked),
        "no_large_trade_observed": sum(x["flow_signal"] == "NO_LARGE_TRADE_OBSERVED" for x in ranked),
        "data_unavailable": sum(x["flow_signal"] == "DATA_UNAVAILABLE" for x in ranked),
    }
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "status": "RESEARCH_ONLY_NOT_VALIDATED",
        "source_file": str(INPUT),
        "method": "Ranks scanner large-trade buy/sell notional imbalance; 20% dominance threshold.",
        "summary": summary,
        "ranked_pairs": ranked,
        "safety": "Not wallet tracking, not proof of accumulation, not a trade recommendation. No orders are placed."
    }


def main():
    if not INPUT.exists():
        raise SystemExit("scanner_results.json missing; run multi_market_scanner.py first.")
    payload = json.loads(INPUT.read_text(encoding="utf-8"))
    report = build_report(payload)
    OUTPUT.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps({"status": report["status"], **report["summary"]}, indent=2))


if __name__ == "__main__":
    main()
