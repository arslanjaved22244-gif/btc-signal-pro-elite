#!/usr/bin/env python3
"""Read-only Binance Spot + USD-M Futures universe scanner. Research-only; no orders."""
import concurrent.futures
import json
import math
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

SPOT_BASES = ("https://api.binance.com", "https://api-gcp.binance.com", "https://data-api.binance.vision")
FUTURES_BASES = ("https://fapi.binance.com", "https://fapi1.binance.com", "https://fapi2.binance.com", "https://fapi3.binance.com", "https://fapi4.binance.com")
SPOT_MIN_QUOTE_VOLUME = 1_000_000.0
FUTURES_MIN_QUOTE_VOLUME = 5_000_000.0
INTERVAL = "15m"
CANDLE_LIMIT = 250
WORKERS = 12
MAX_LARGE_TRADE_FLOW_SYMBOLS = 100
OUTPUT = "scanner_results.json"


def get_json(bases, path, params=None, timeout=8):
    query = urllib.parse.urlencode(params or {})
    errors = []
    # Fail fast on permanent HTTP blocks (403/418/451) instead of spending
    # several minutes retrying an endpoint that cannot serve this runner.
    for base in bases:
        url = base + path + (("?" + query) if query else "")
        for attempt in range(2):
            req = urllib.request.Request(url, headers={
                "User-Agent": "BTC-Signal-Pro-Elite-Multi-Market-Scanner/1.2",
                "Accept": "application/json",
                "Cache-Control": "no-cache",
                "Connection": "close",
            })
            try:
                with urllib.request.urlopen(req, timeout=timeout) as response:
                    raw = response.read()
                if not raw or not raw.strip():
                    raise ValueError(f"Empty response from {base}{path}")
                try:
                    payload = json.loads(raw.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                    preview = raw[:160].decode("utf-8", errors="replace")
                    raise ValueError(f"Non-JSON response from {base}{path}: {preview!r}") from exc
                if isinstance(payload, dict) and payload.get("code") not in (None, 0):
                    raise ValueError(f"Binance API error from {base}{path}: {payload}")
                return payload
            except urllib.error.HTTPError as exc:
                errors.append(f"{base}: HTTP {exc.code}: {str(exc.reason)[:120]}")
                if exc.code in (400, 401, 403, 404, 418, 451):
                    break
                if attempt == 0:
                    time.sleep(0.4)
            except (TimeoutError, urllib.error.URLError, ValueError, OSError) as exc:
                errors.append(f"{base}: {type(exc).__name__}: {str(exc)[:140]}")
                if attempt == 0:
                    time.sleep(0.4)
    raise RuntimeError("All Binance endpoints failed quickly: " + " | ".join(errors[-8:]))


def ema(values, period):
    alpha = 2.0 / (period + 1.0)
    out = [values[0]]
    for value in values[1:]:
        out.append(alpha * value + (1.0 - alpha) * out[-1])
    return out


def rsi(values, period=14):
    changes = [b-a for a,b in zip(values[:-1], values[1:])]
    if len(changes) < period:
        return 50.0
    gains = sum(max(x,0) for x in changes[:period]) / period
    losses = sum(max(-x,0) for x in changes[:period]) / period
    for change in changes[period:]:
        gains = (gains*(period-1)+max(change,0))/period
        losses = (losses*(period-1)+max(-change,0))/period
    if losses == 0:
        return 100.0 if gains else 50.0
    return 100.0 - 100.0/(1.0+gains/losses)


def analyze_large_trade_flow(market, symbol, threshold_usdt=100_000.0):
    """Large aggressive trades proxy; not wallet identity or proof of whale accumulation."""
    bases = SPOT_BASES if market == "SPOT" else FUTURES_BASES
    path = "/api/v3/aggTrades" if market == "SPOT" else "/fapi/v1/aggTrades"
    try:
        rows = get_json(bases, path, {"symbol": symbol, "limit": 100})
        buys = sells = 0.0
        buy_count = sell_count = 0
        largest = 0.0
        for trade in rows:
            notional = float(trade.get("p", 0)) * float(trade.get("q", 0))
            if not math.isfinite(notional) or notional < threshold_usdt:
                continue
            # m=True means buyer was maker, so aggressive side was SELL.
            if trade.get("m") is True:
                sells += notional
                sell_count += 1
            else:
                buys += notional
                buy_count += 1
            largest = max(largest, notional)
        total = buys + sells
        return {
            "status": "OBSERVED_LARGE_TRADE_PROXY",
            "threshold_usdt": threshold_usdt,
            "sampled_aggregate_trades": len(rows),
            "large_buy_notional_usdt": round(buys, 2),
            "large_sell_notional_usdt": round(sells, 2),
            "large_trade_net_buy_usdt": round(buys - sells, 2),
            "large_buy_count": buy_count,
            "large_sell_count": sell_count,
            "largest_sampled_trade_usdt": round(largest, 2),
            "interpretation": "Aggressive large-trade proxy only; does not identify wallet owners or prove accumulation."
        }
    except Exception as exc:
        return {"status": "UNAVAILABLE", "error": str(exc)[:200]}


def analyze_symbol(market, symbol, quote_volume):
    bases = SPOT_BASES if market == "SPOT" else FUTURES_BASES
    path = "/api/v3/klines" if market == "SPOT" else "/fapi/v1/klines"
    try:
        raw = get_json(bases, path, {"symbol": symbol, "interval": INTERVAL, "limit": CANDLE_LIMIT})
        now_ms = int(time.time()*1000)
        rows = [x for x in raw if int(x[6]) < now_ms]
        if len(rows) < 60:
            raise ValueError("Insufficient completed 15m candles")
        closes = [float(x[4]) for x in rows]
        highs = [float(x[2]) for x in rows]
        lows = [float(x[3]) for x in rows]
        e20, e50 = ema(closes,20)[-1], ema(closes,50)[-1]
        r = rsi(closes)
        fast, slow = ema(closes,12), ema(closes,26)
        macd_line = [a-b for a,b in zip(fast,slow)]
        signal_line = ema(macd_line,9)
        hist = macd_line[-1]-signal_line[-1]
        true_ranges = [max(highs[i]-lows[i], abs(highs[i]-closes[i-1]), abs(lows[i]-closes[i-1])) for i in range(1,len(rows))]
        atr = sum(true_ranges[-14:])/14
        price = closes[-1]
        direction = "WAIT"
        if price > e20 > e50 and 52 <= r <= 70 and hist > 0:
            direction = "LONG"
        elif price < e20 < e50 and 30 <= r <= 48 and hist < 0:
            direction = "SHORT"
        stop = target1 = target2 = None
        if direction != "WAIT" and atr > 0 and price > 0:
            risk = 1.5*atr
            stop = price-risk if direction=="LONG" else price+risk
            target1 = price+1.5*risk if direction=="LONG" else price-1.5*risk
            target2 = price+2.5*risk if direction=="LONG" else price-2.5*risk
        return {
            "market": market, "symbol": symbol, "status": "RESEARCH_ONLY_NOT_VALIDATED",
            "direction": direction, "price": round(price,10),
            "quote_volume_24h": round(quote_volume,2), "timeframe": INTERVAL,
            "ema20": round(e20,10), "ema50": round(e50,10), "rsi14": round(r,2),
            "macd_histogram": round(hist,10), "atr14": round(atr,10),
            "entry_reference": round(price,10) if direction!="WAIT" else None,
            "stop_loss": round(stop,10) if stop is not None else None,
            "take_profit_1": round(target1,10) if target1 is not None else None,
            "take_profit_2": round(target2,10) if target2 is not None else None,
            "last_closed_candle_time": int(rows[-1][0]),
            "reason": "15m EMA20/EMA50 + RSI + MACD heuristic; research only, not live-approved."
        }
    except Exception as exc:
        return {"market":market,"symbol":symbol,"status":"DATA_UNAVAILABLE","direction":"WAIT",
                "quote_volume_24h":round(quote_volume,2),"timeframe":INTERVAL,"error":str(exc)[:240]}


def discover(market):
    if market == "SPOT":
        info = get_json(SPOT_BASES, "/api/v3/exchangeInfo")
        tickers = get_json(SPOT_BASES, "/api/v3/ticker/24hr")
        eligible = {x["symbol"] for x in info.get("symbols", [])
                    if x.get("status")=="TRADING" and x.get("quoteAsset")=="USDT"
                    and x.get("isSpotTradingAllowed", True)}
        floor = SPOT_MIN_QUOTE_VOLUME
    else:
        info = get_json(FUTURES_BASES, "/fapi/v1/exchangeInfo")
        tickers = get_json(FUTURES_BASES, "/fapi/v1/ticker/24hr")
        eligible = {x["symbol"] for x in info.get("symbols", [])
                    if x.get("status")=="TRADING" and x.get("contractType")=="PERPETUAL"
                    and x.get("quoteAsset")=="USDT"}
        floor = FUTURES_MIN_QUOTE_VOLUME
    volume = {}
    for item in tickers:
        symbol = item.get("symbol")
        if symbol in eligible:
            try:
                qv = float(item.get("quoteVolume",0))
                if math.isfinite(qv) and qv >= floor:
                    volume[symbol] = qv
            except (TypeError,ValueError):
                pass
    return len(eligible), floor, volume


def scan_market(market):
    universe_count, floor, symbols = discover(market)
    results = []
    # All active USDT pairs meeting the stated liquidity floor are analyzed.
    with concurrent.futures.ThreadPoolExecutor(max_workers=WORKERS) as pool:
        futures = [pool.submit(analyze_symbol,market,symbol,qv) for symbol,qv in symbols.items()]
        for future in concurrent.futures.as_completed(futures):
            results.append(future.result())
    results.sort(key=lambda x:(x.get("direction")=="WAIT", -x.get("quote_volume_24h",0)))
    # Analyze every liquid pair's closed 15m candles, but sample large-trade
    # flow only for the 100 highest-volume pairs per market. Sampling flow for
    # every listed pair can exceed GitHub Actions' time/rate limits.
    flow_sample = sorted(results, key=lambda x: x.get("quote_volume_24h", 0), reverse=True)[:MAX_LARGE_TRADE_FLOW_SYMBOLS]
    with concurrent.futures.ThreadPoolExecutor(max_workers=WORKERS) as pool:
        flow_jobs = {
            pool.submit(analyze_large_trade_flow, market, item["symbol"]): item
            for item in flow_sample
        }
        for future in concurrent.futures.as_completed(flow_jobs):
            flow_jobs[future]["large_trade_flow"] = future.result()
    sampled_symbols = {item["symbol"] for item in flow_sample}
    for item in results:
        if item["symbol"] not in sampled_symbols:
            item["large_trade_flow"] = {
                "status": "NOT_SAMPLED",
                "reason": "Large-trade flow sampling is limited to the 100 highest-volume pairs per market."
            }
    return {
        "eligible_usdt_pairs":universe_count,
        "pairs_above_liquidity_floor":len(symbols),
        "liquidity_floor_quote_volume_usdt":floor,
        "analyzed":len(results),
        "large_trade_flow_sampled":len(flow_sample),
        "large_trade_flow_sample_limit":MAX_LARGE_TRADE_FLOW_SYMBOLS,
        "results":results
    }


def main():
    generated = datetime.now(timezone.utc).isoformat()
    payload = {
        "generated_at":generated,
        "status":"RESEARCH_ONLY_NOT_VALIDATED",
        "markets":{},
        "safety":"Spot and USD-M perpetual results are separate research candidates. No orders, no live approval, no override of BTC institutional quality gates.",
        "scanner_rules":{"timeframe":INTERVAL,"closed_candles_only":True,
            "spot_min_quote_volume_usdt":SPOT_MIN_QUOTE_VOLUME,
            "usdtm_futures_min_quote_volume_usdt":FUTURES_MIN_QUOTE_VOLUME,
            "signals":"EMA20/EMA50 + RSI14 + MACD histogram confluence; otherwise WAIT",
            "large_trade_flow":"100 most recent aggregate trades sampled for up to the 100 highest-volume pairs per market; >=100000 USDT trade threshold"}
    }
    errors=[]
    for market in ("SPOT","USDT_M_FUTURES"):
        try:
            # Separate the Spot and Futures requests to reduce burst pressure.
            if market == "USDT_M_FUTURES":
                time.sleep(2.0)
            payload["markets"][market]=scan_market(market)
        except Exception as exc:
            payload["markets"][market]={"error":str(exc),"eligible_usdt_pairs":0,"pairs_above_liquidity_floor":0,"analyzed":0,"results":[]}
            errors.append(market+": "+str(exc))
    with open(OUTPUT,"w",encoding="utf-8") as f:
        json.dump(payload,f,indent=2)
    summary={k:{"eligible":v.get("eligible_usdt_pairs",0),"liquid":v.get("pairs_above_liquidity_floor",0),
                "analyzed":v.get("analyzed",0),"long":sum(x.get("direction")=="LONG" for x in v.get("results",[])),
                "short":sum(x.get("direction")=="SHORT" for x in v.get("results",[]))}
             for k,v in payload["markets"].items()}
    print(json.dumps({"generated_at":generated,"summary":summary,"errors":errors},indent=2))
    if all(not payload["markets"].get(k,{}).get("results") for k in ("SPOT","USDT_M_FUTURES")):
        raise SystemExit("Both market scans failed; no empty-success publication.")


if __name__=="__main__":
    main()
