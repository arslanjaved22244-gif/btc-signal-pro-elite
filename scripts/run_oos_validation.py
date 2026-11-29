#!/usr/bin/env python3
"""Fetch real public BTC perpetual Futures candles and run the fixed OOS gate."""
# Fresh OOS validation run requested; keep this evaluator deterministic and fail-closed.
import json
from datetime import datetime, timezone
from pathlib import Path
import sys

# Executed as a script, so add the repository root to the module search path.
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import market_data
import rule_strategy


def main():
    report = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "symbol": "BTCUSDT",
        "market": "perpetual Futures",
        "status": "NOT_VALIDATED",
        "passed": False,
        "warning": "A successful workflow run means the evaluation completed, not that the strategy is profitable.",
    }
    try:
        market = market_data.collect()
        frames = market.get("timeframes", {})
        inputs = {}
        counts = {}
        for timeframe in ("5m", "15m", "1h", "4h"):
            frame = frames.get(timeframe, {})
            rows = frame.get("candles", [])
            counts[timeframe] = len(rows) if isinstance(rows, list) else 0
            inputs[timeframe] = {
                "ok": frame.get("ok") is True,
                "candles": rows if isinstance(rows, list) else [],
            }
        result = rule_strategy.evaluate(inputs)
        report.update({
            "exchange": market.get("market_type") or market.get("source"),
            "data_generated_at": market.get("generated_at"),
            "data_quality": market.get("data_quality"),
            "candle_counts": counts,
            "strategy_validation": result,
            "status": result.get("status", "NOT_VALIDATED"),
            "passed": result.get("passed") is True,
        })
    except Exception as exc:
        report["error"] = f"{type(exc).__name__}: {exc}"
    Path("oos_validation_report.json").write_text(
        json.dumps(report, indent=2, sort_keys=True), encoding="utf-8"
    )
    print(json.dumps(report, indent=2, sort_keys=True))
    # Keep the workflow green when the strategy honestly fails its profitability
    # gate; the JSON report carries the decision and the signal remains WAIT.


if __name__ == "__main__":
    main()
