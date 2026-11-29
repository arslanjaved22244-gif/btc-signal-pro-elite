#!/usr/bin/env python3
"""Public-perpetual-market research adapter. Research-only; never places orders."""
import json
import math
from datetime import datetime, timezone

import ccxt
import numpy as np
import pandas as pd
import talib
import vectorbt as vbt

# Use OKX public swap candles: GitHub-hosted runners can be geo-blocked by Binance.
EXCHANGE_ID = "okx"
SYMBOL = "BTC/USDT:USDT"
TIMEFRAME = "15m"
LIMIT = 1000
FEE_RATE = 0.0005       # 5 bps per side; conservative placeholder, verify account tier
SLIPPAGE_RATE = 0.0002  # 2 bps per side; modeling assumption, not measured execution


def finite(value):
    try:
        number = float(value)
        return round(number, 6) if math.isfinite(number) else None
    except (TypeError, ValueError):
        return None


def main():
    exchange_class = getattr(ccxt, EXCHANGE_ID)
    exchange = exchange_class({"enableRateLimit": True, "timeout": 20000})
    try:
        exchange.load_markets()
        if SYMBOL not in exchange.markets:
            raise RuntimeError(f"{SYMBOL} is not available from {EXCHANGE_ID}")
        raw = exchange.fetch_ohlcv(SYMBOL, timeframe=TIMEFRAME, limit=LIMIT)
    except Exception as exc:
        raise RuntimeError(
            f"Public {EXCHANGE_ID} market-data request failed for {SYMBOL}; "
            "research is blocked rather than silently switching instruments. "
            f"Original error: {type(exc).__name__}: {exc}"
        ) from exc

    if len(raw) < 250:
        raise RuntimeError(f"Only {len(raw)} candles received; at least 250 required")

    frame = pd.DataFrame(raw, columns=["timestamp", "open", "high", "low", "close", "volume"])
    now_ms = exchange.milliseconds()
    frame = frame.loc[frame["timestamp"] + 15 * 60 * 1000 <= now_ms].copy()
    if len(frame) < 250:
        raise RuntimeError("Insufficient completed candles after removing the still-open candle")
    frame["time"] = pd.to_datetime(frame["timestamp"], unit="ms", utc=True)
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

    # Signals are deliberately conservative research candidates, not production approvals.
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
        "exchange": "OKX public perpetual market data",
        "symbol": SYMBOL,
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
            "note": "Assumptions must be replaced with the user's actual fee tier and realistic slippage."
        },
        "vectorbt_metrics": stats_json,
        "strategy": "EMA20/EMA50 trend + RSI14 + 5% relative volume confirmation; exit on EMA20 loss or RSI reversal.",
        "warning": "OKX data is a research proxy, not Binance execution data. Historical metrics are not proof of future profitability and do not affect the validated production signal."
    }
    with open("external_research_report.json", "w", encoding="utf-8") as handle:
        json.dump(report, handle, indent=2, allow_nan=False)
    print(json.dumps({
        "status": report["status"],
        "exchange": EXCHANGE_ID,
        "symbol": SYMBOL,
        "candles": len(frame),
        "latest_candidate": latest_direction,
        "metrics": {k: stats_json.get(k) for k in ("Total Trades", "Win Rate [%]", "Total Return [%]", "Max Drawdown [%]", "Profit Factor")}
    }, indent=2))


if __name__ == "__main__":
    main()
