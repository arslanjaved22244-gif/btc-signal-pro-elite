#!/usr/bin/env python3
"""CCXT + TA-Lib + VectorBT research adapter. Research-only; never places orders."""
import json
import math
import os
import sys
from datetime import datetime, timezone

import ccxt
import numpy as np
import pandas as pd
import talib
import vectorbt as vbt

# Make the repository root importable when this script is run from research_stack/.
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from walk_forward_optimizer import walk_forward

TIMEFRAME = "15m"
LIMIT = 1000
FEE_RATE = 0.0005       # 5 bps per side; conservative placeholder, verify account tier
SLIPPAGE_RATE = 0.0002  # 2 bps per side; modeling assumption, not measured execution
EXCHANGES = ("okx", "bybit", "binanceusdm")
SYMBOLS = {
    "okx": "BTC/USDT:USDT",
    "bybit": "BTC/USDT:USDT",
    "binanceusdm": "BTC/USDT:USDT",
}


def finite(value):
    try:
        number = float(value)
        return round(number, 6) if math.isfinite(number) else None
    except (TypeError, ValueError):
        return None


def load_public_candles():
    """Fetch a rolling 60-day completed-candle history with exchange fallback."""
    failures = []
    timeframe_ms = 15 * 60 * 1000
    now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
    since_start = now_ms - 60 * 24 * 60 * 60 * 1000
    for exchange_id in EXCHANGES:
        exchange = None
        try:
            exchange_class = getattr(ccxt, exchange_id)
            exchange = exchange_class({
                "enableRateLimit": True,
                "timeout": 30000,
                "options": {"defaultType": "swap"},
            })
            exchange.load_markets()
            symbol = SYMBOLS[exchange_id]
            if symbol not in exchange.markets:
                raise RuntimeError(f"{symbol} unavailable on {exchange_id}")

            # Paginate instead of testing only the exchange's latest ~300 candles.
            candles_by_time = {}
            since = since_start
            for _ in range(40):
                batch = exchange.fetch_ohlcv(
                    symbol, timeframe=TIMEFRAME, since=since, limit=1000
                )
                if not batch:
                    break
                newest = int(batch[-1][0])
                for row in batch:
                    stamp = int(row[0])
                    if stamp + timeframe_ms <= now_ms:
                        candles_by_time[stamp] = row
                next_since = newest + timeframe_ms
                if next_since <= since or newest + timeframe_ms >= now_ms:
                    break
                since = next_since
                if len(candles_by_time) >= 5000:
                    break

            raw = [candles_by_time[key] for key in sorted(candles_by_time)]
            if len(raw) < 2000:
                raise RuntimeError(
                    f"Only {len(raw)} completed candles collected; at least 2000 required"
                )
            return exchange_id, symbol, raw
        except Exception as exc:
            message = f"{exchange_id}: {type(exc).__name__}: {str(exc)[:350]}"
            failures.append(message)
            if exchange is not None:
                try:
                    exchange.close()
                except Exception:
                    pass
    raise RuntimeError("All public perpetual data sources failed: " + " | ".join(failures))

def main():
    exchange_id, symbol, raw = load_public_candles()
    frame = pd.DataFrame(raw, columns=["timestamp", "open", "high", "low", "close", "volume"])
    frame = frame.drop_duplicates(subset=["timestamp"]).sort_values("timestamp").reset_index(drop=True)
    if len(frame) < 250 or not frame["timestamp"].is_monotonic_increasing:
        raise RuntimeError("Candle history is incomplete or not chronological")
    frame["time"] = pd.to_datetime(frame["timestamp"], unit="ms", utc=True)
    # Evaluate the repository's cost-aware three-fold optimizer on these same closed candles.
    optimizer_candles = [
        {"time": int(row.timestamp), "open": float(row.open), "high": float(row.high),
         "low": float(row.low), "close": float(row.close), "volume": float(row.volume)}
        for row in frame.itertuples(index=False)
    ]
    walk_forward_report = walk_forward(optimizer_candles, fee_bps=5.0, slippage_bps=2.0)
    close = frame["close"].astype(float)
    high = frame["high"].astype(float)
    low = frame["low"].astype(float)
    volume = frame["volume"].astype(float)

    ema20 = pd.Series(talib.EMA(close.to_numpy(), timeperiod=20), index=frame.index)
    ema50 = pd.Series(talib.EMA(close.to_numpy(), timeperiod=50), index=frame.index)
    rsi14 = pd.Series(talib.RSI(close.to_numpy(), timeperiod=14), index=frame.index)
    atr14 = pd.Series(talib.ATR(high.to_numpy(), low.to_numpy(), close.to_numpy(), timeperiod=14), index=frame.index)
    vol_mean = volume.rolling(20).mean()
    ready = ema20.notna() & ema50.notna() & rsi14.notna() & atr14.notna() & vol_mean.notna()

    # Conservative candidate only; this report is not a production approval.
    long_entries = ready & (close > ema20) & (ema20 > ema50) & rsi14.between(52, 68) & (volume > vol_mean * 1.05)
    long_exits = ready & ((close < ema20) | (rsi14 < 48))
    short_entries = ready & (close < ema20) & (ema20 < ema50) & rsi14.between(32, 48) & (volume > vol_mean * 1.05)
    short_exits = ready & ((close > ema20) | (rsi14 > 52))

    portfolio = vbt.Portfolio.from_signals(
        close,
        entries=long_entries,
        exits=long_exits,
        short_entries=short_entries,
        short_exits=short_exits,
        fees=FEE_RATE,
        slippage=SLIPPAGE_RATE,
        init_cash=1000.0,
        freq="15min",
    )
    stats = portfolio.stats()
    stats_json = {}
    for key, value in stats.items():
        if isinstance(value, (np.integer, int)):
            stats_json[str(key)] = int(value)
        elif isinstance(value, (np.floating, float)):
            stats_json[str(key)] = finite(value)
        else:
            stats_json[str(key)] = str(value)

    last = len(frame) - 1
    latest_direction = "WAIT"
    if bool(long_entries.iloc[last]):
        latest_direction = "LONG_RESEARCH"
    elif bool(short_entries.iloc[last]):
        latest_direction = "SHORT_RESEARCH"

    report = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "status": "RESEARCH_ONLY_NOT_VALIDATED",
        "authorization": "NO_LIVE_APPROVAL_NO_ORDERS",
        "engine": "CCXT + TA-Lib + VectorBT",
        "exchange": exchange_id,
        "data_source_policy": "Public perpetual market data; tries OKX, Bybit, then Binance USD-M",
        "symbol": symbol,
        "timeframe": TIMEFRAME,
        "completed_candles": int(len(frame)),
        "first_candle": frame["time"].iloc[0].isoformat(),
        "last_closed_candle": frame["time"].iloc[-1].isoformat(),
        "latest_candidate": latest_direction,
        "latest_price": finite(close.iloc[-1]),
        "latest_ema20": finite(ema20.iloc[-1]),
        "latest_ema50": finite(ema50.iloc[-1]),
        "latest_rsi14": finite(rsi14.iloc[-1]),
        "latest_atr14": finite(atr14.iloc[-1]),
        "assumptions": {
            "fee_per_side": FEE_RATE,
            "slippage_per_side": SLIPPAGE_RATE,
            "initial_cash_usdt": 1000.0,
            "note": "Assumptions must be replaced with actual fee tier and realistic slippage."
        },
        "vectorbt_metrics": stats_json,
        "walk_forward_optimizer": walk_forward_report,
        "strategy": "EMA20/EMA50 trend + RSI14 + 5% relative volume confirmation; exit on EMA20 loss or RSI reversal.",
        "warning": "One-symbol research run. Historical metrics are not proof of future profitability and do not affect the validated production signal."
    }
    with open("external_research_report.json", "w", encoding="utf-8") as handle:
        json.dump(report, handle, indent=2, allow_nan=False)
    print(json.dumps({
        "status": report["status"],
        "exchange": exchange_id,
        "symbol": symbol,
        "candles": len(frame),
        "latest_candidate": latest_direction,
        "metrics": {k: stats_json.get(k) for k in ("Total Trades", "Win Rate [%]", "Total Return [%]", "Max Drawdown [%]", "Profit Factor")},
        "walk_forward_status": walk_forward_report["status"],
        "walk_forward_summary": walk_forward_report["summary"]
    }, indent=2))


if __name__ == "__main__":
    main()
