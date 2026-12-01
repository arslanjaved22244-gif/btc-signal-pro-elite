#!/usr/bin/env python3
"""Fail over degraded Binance snapshots to live OKX USDT perpetual Futures.
Only closed native 15m candles are strategy inputs; UTC 4H/1D are aggregated locally.
"""
import json
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone, timedelta

OUT = "market_data.json"
SYMBOLS = ("BTCUSDT", "ETHUSDT", "BNBUSDT", "SOLUSDT", "XRPUSDT")
INST = {s: s[:-4] + "-USDT-SWAP" for s in SYMBOLS}
INTERVAL_MS = 900_000
TIMEFRAMES = ("15m", "4h", "1d")


def get_json(url, timeout=15):
    req = urllib.request.Request(url, headers={"User-Agent": "BTC-Signal-Pro-Elite/7.0", "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as response:
        data = json.loads(response.read().decode("utf-8"))
    if not isinstance(data, dict) or data.get("code") != "0":
        raise RuntimeError("OKX API error: " + str(data)[:300])
    return data.get("data", [])


def aggregate(rows, count, timeframe):
    result = []
    width = count * INTERVAL_MS
    for i in range(0, len(rows), count):
        group = rows[i:i + count]
        if len(group) != count:
            continue
        first = group[0]["time"]
        if first % width or any(group[j]["time"] != first + j * INTERVAL_MS for j in range(count)):
            continue
        result.append({
            "time": first, "open": group[0]["open"],
            "high": max(x["high"] for x in group), "low": min(x["low"] for x in group),
            "close": group[-1]["close"], "volume": sum(x["volume"] for x in group),
            "quote_volume": sum(x["quote_volume"] for x in group), "trades": 0,
            "taker_buy_base": 0.0, "taker_buy_quote": 0.0,
            "source_candles": count, "timeframe": timeframe
        })
    return result


def fetch_15m(symbol, start_ms, end_ms):
    inst = INST[symbol]
    rows, cursor = {}, None
    # OKX returns newest-first. 'after' pages toward older candles.
    for _ in range(120):
        params = {"instId": inst, "bar": "15m", "limit": "300"}
        if cursor is not None:
            params["after"] = str(cursor)
        url = "https://www.okx.com/api/v5/market/history-candles?" + urllib.parse.urlencode(params)
        page = get_json(url)
        if not page:
            break
        stamps = []
        for item in page:
            if len(item) < 9 or str(item[8]) != "1":
                continue
            stamp = int(item[0])
            stamps.append(stamp)
            if start_ms <= stamp < end_ms:
                rows[stamp] = {
                    "time": stamp, "open": float(item[1]), "high": float(item[2]),
                    "low": float(item[3]), "close": float(item[4]),
                    "volume": float(item[5]), "quote_volume": float(item[7]),
                    "close_time": stamp + INTERVAL_MS - 1, "trades": 0,
                    "taker_buy_base": 0.0, "taker_buy_quote": 0.0
                }
        if not stamps or min(stamps) <= start_ms:
            break
        next_cursor = min(stamps)
        if cursor == next_cursor:
            break
        cursor = next_cursor
        time.sleep(0.11)
    result = [rows[k] for k in sorted(rows)]
    expected = list(range(start_ms, end_ms, INTERVAL_MS))
    if [x["time"] for x in result] != expected:
        raise RuntimeError(f"{symbol}: OKX history incomplete; expected {len(expected)} closed 15m candles, got {len(result)}")
    return result


def feed(path, params):
    query = urllib.parse.urlencode(params)
    try:
        data = get_json("https://www.okx.com" + path + "?" + query)
        return {"ok": bool(data), "data": data, "latency_ms": None}
    except Exception as exc:
        return {"ok": False, "error": str(exc)[:300], "latency_ms": None}


def collect():
    now = datetime.now(timezone.utc)
    now_ms = int(now.timestamp() * 1000)
    end_ms = (now_ms // INTERVAL_MS) * INTERVAL_MS
    end_day = datetime.fromtimestamp(end_ms / 1000, timezone.utc).date()
    start_day = end_day - timedelta(days=220)
    start_ms = int(datetime(start_day.year, start_day.month, start_day.day, tzinfo=timezone.utc).timestamp() * 1000)
    collected = {}
    errors = {}
    for symbol in SYMBOLS:
        try:
            native = fetch_15m(symbol, start_ms, end_ms)
            four_hour = aggregate(native, 16, "4h")
            daily = aggregate(native, 96, "1d")
            if len(four_hour) < 205 or len(daily) < 205:
                raise RuntimeError(f"{symbol}: insufficient complete 4H/1D history ({len(four_hour)}/{len(daily)})")
            collected[symbol] = {
                "symbol": symbol, "market_type": "OKX_USDT_SWAP", "candle_source": "OKX_USDT_PERPETUAL_15M",
                "timeframes": {
                    "15m": {"ok": True, "candles": native, "age_seconds": max(0, (now_ms-native[-1]["time"])//1000)},
                    "4h": {"ok": True, "candles": four_hour, "age_seconds": max(0, (now_ms-four_hour[-1]["time"])//1000)},
                    "1d": {"ok": True, "candles": daily, "age_seconds": max(0, (now_ms-daily[-1]["time"])//1000)}
                },
                "counts": {"15m": len(native), "4h": len(four_hour), "1d": len(daily)}
            }
        except Exception as exc:
            errors[symbol] = str(exc)
    if errors or len(collected) != len(SYMBOLS):
        raise RuntimeError("OKX failover incomplete; refusing to publish directional data: " + json.dumps(errors))
    primary = collected["BTCUSDT"]
    inst = INST["BTCUSDT"]
    feeds = {
        "mark_price_funding": feed("/api/v5/public/funding-rate", {"instId": inst}),
        "open_interest_current": feed("/api/v5/public/open-interest", {"instId": inst}),
        "order_book": feed("/api/v5/market/books", {"instId": inst, "sz": "100"}),
        "recent_agg_trades": feed("/api/v5/market/trades", {"instId": inst, "limit": "500"})
    }
    derived = {"cvd_base": None, "note": "OKX public trade snapshot; CVD unavailable until normalized trade-flow aggregation is added."}
    if feeds["recent_agg_trades"]["ok"]:
        buys = sells = 0.0
        for trade in feeds["recent_agg_trades"]["data"]:
            size = float(trade.get("sz", 0) or 0)
            if str(trade.get("side", "")).lower() == "buy":
                buys += size
            elif str(trade.get("side", "")).lower() == "sell":
                sells += size
        derived.update({"cvd_base": round(buys-sells, 8), "aggressive_buy_base": buys, "aggressive_sell_base": sells})
    if feeds["order_book"]["ok"] and feeds["order_book"]["data"]:
        book = feeds["order_book"]["data"][0]
        bid = sum(float(x[0])*float(x[1]) for x in book.get("bids", [])[:20])
        ask = sum(float(x[0])*float(x[1]) for x in book.get("asks", [])[:20])
        derived["order_book_imbalance"] = round((bid-ask)/(bid+ask), 6) if bid+ask else None
    ages = {"15m": 1800, "4h": 28800, "1d": 172800}
    freshness = {s: all(collected[s]["timeframes"][tf]["age_seconds"] <= ages[tf] for tf in TIMEFRAMES) for s in SYMBOLS}
    healthy = all(freshness.values())
    payload = {
        "system": "BTC Signal Pro Elite Five Coin Futures Data Engine",
        "version": "7.0-okx-live-futures-failover", "symbol": "BTCUSDT",
        "market_type": "OKX_USDT_SWAP", "exchange": "OKX",
        "generated_at": now.isoformat(), "source": "OKX USDT perpetual native closed 15m; UTC 4H/1D aggregates",
        "symbols": collected, "symbol_errors": {}, "candle_source_by_symbol": {s: collected[s]["candle_source"] for s in SYMBOLS},
        "timeframes": primary["timeframes"], "feeds": feeds, "derived": derived,
        "data_quality": {
            "core_timeframes_ok": True, "history_coverage_ok": True, "all_symbols_fresh": healthy,
            "futures_only": True, "status": "HEALTHY" if healthy else "DEGRADED",
            "required_symbols": list(SYMBOLS), "symbol_freshness": freshness,
            "timeframes_used": list(TIMEFRAMES), "candle_strategy_inputs": list(TIMEFRAMES),
            "provider": "OKX", "fallback_provider": "Bitget not yet activated",
            "warnings": [] if healthy else ["One or more OKX perpetual feeds are stale; directional signal remains WAIT."]
        }
    }
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2)
    print(json.dumps({"provider": "OKX", "status": payload["data_quality"]["status"],
                      "symbols": payload["data_quality"]["symbol_freshness"],
                      "counts": {s: collected[s]["counts"] for s in SYMBOLS}}, indent=2))
    if not healthy:
        raise SystemExit("OKX candles are not live-fresh; signal must remain WAIT.")


if __name__ == "__main__":
    try:
        with open(OUT, "r", encoding="utf-8") as f:
            existing = json.load(f)
    except Exception:
        existing = {}
    if existing.get("data_quality", {}).get("status") == "HEALTHY" and existing.get("exchange") == "Binance":
        print("Binance native Futures data is healthy; alternate provider not needed.")
    else:
        collect()
