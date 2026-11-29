#!/usr/bin/env python3
"""Fetch a multi-page history of OKX BTC perpetual candles for walk-forward research."""
import argparse
import json
import time
from pathlib import Path

import ccxt

SYMBOL = "BTC/USDT:USDT"
TIMEFRAME = "5m"
TIMEFRAME_MS = 5 * 60 * 1000
TARGET_CANDLES = 1500
PAGE_SIZE = 300


def fetch_closed_candles(target=TARGET_CANDLES):
    exchange = ccxt.okx({"enableRateLimit": True, "timeout": 20000})
    exchange.load_markets()
    if SYMBOL not in exchange.markets:
        raise RuntimeError(f"OKX public swap market {SYMBOL} is unavailable")
    now_ms = exchange.milliseconds()
    since = now_ms - (target + 10) * TIMEFRAME_MS
    by_timestamp = {}
    attempts = 0
    while len(by_timestamp) < target and attempts < 12:
        attempts += 1
        rows = exchange.fetch_ohlcv(SYMBOL, timeframe=TIMEFRAME, since=since, limit=PAGE_SIZE)
        if not rows:
            break
        for row in rows:
            stamp = int(row[0])
            if stamp + TIMEFRAME_MS <= now_ms:
                by_timestamp[stamp] = {
                    "time": stamp, "open": float(row[1]), "high": float(row[2]),
                    "low": float(row[3]), "close": float(row[4]), "volume": float(row[5])
                }
        next_since = int(rows[-1][0]) + TIMEFRAME_MS
        if next_since <= since:
            raise RuntimeError("OKX pagination did not advance; refusing duplicate/partial history")
        since = next_since
        if len(rows) < 2:
            break
        time.sleep(exchange.rateLimit / 1000.0)
    candles = [by_timestamp[k] for k in sorted(by_timestamp)]
    if len(candles) < 1000:
        raise RuntimeError(f"Only {len(candles)} completed 5m candles collected; need at least 1000")
    if any(b["time"] <= a["time"] for a, b in zip(candles, candles[1:])):
        raise RuntimeError("Candle timestamps are not strictly increasing")
    return candles[-target:]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", default="okx_5m_candles.json")
    parser.add_argument("--target", type=int, default=TARGET_CANDLES)
    args = parser.parse_args()
    if args.target < 1000:
        parser.error("--target must be at least 1000")
    rows = fetch_closed_candles(args.target)
    Path(args.output).write_text(json.dumps(rows), encoding="utf-8")
    print(json.dumps({
        "exchange": "OKX", "symbol": SYMBOL, "timeframe": TIMEFRAME,
        "completed_candles": len(rows),
        "first_closed_candle_ms": rows[0]["time"],
        "last_closed_candle_ms": rows[-1]["time"],
        "data_role": "RESEARCH_PROXY_NOT_BINANCE_EXECUTION_DATA"
    }, indent=2))


if __name__ == "__main__":
    main()
