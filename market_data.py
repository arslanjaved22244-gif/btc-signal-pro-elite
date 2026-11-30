#!/usr/bin/env python3
"""Five-symbol Binance USD-M Futures collector: native 15m, UTC 4H and UTC 1D only.

Only native 15m candle data is fetched or published. 4H and 1D are
aggregated only from complete, gap-free native 15m candles.
"""
import json
import time
import csv
import io
import zipfile
import calendar
import urllib.parse
import urllib.request
import urllib.error
from datetime import datetime, timedelta, timezone

BASES = [
    "https://fapi.binance.com", "https://fapi1.binance.com",
    "https://fapi2.binance.com", "https://fapi3.binance.com",
    "https://fapi4.binance.com"
]
BASE = BASES[0]
SYMBOL = "BTCUSDT"
SYMBOLS = ("BTCUSDT", "ETHUSDT", "BNBUSDT", "SOLUSDT", "XRPUSDT")
OUT = "market_data.json"
TIMEFRAMES = ("15m", "4h", "1d")
FIFTEEN_MINUTES_MS = 15 * 60 * 1000


def request_json(path, params=None, timeout=6):
    query = urllib.parse.urlencode(params or {})
    global BASE
    errors = []
    # Try every official Binance USD-M REST hostname before falling back
    # to archives. Some runner regions can reach fapi1-fapi4 even when the
    # primary fapi.binance.com hostname is unavailable.
    hosts = [BASE] + [x for x in BASES if x != BASE]
    for host in hosts:
        url = host + path + (("?" + query) if query else "")
        req = urllib.request.Request(url, headers={
            "User-Agent": "Mozilla/5.0 BTC-Signal-Pro-Elite/6.3",
            "Accept": "application/json",
            "Accept-Encoding": "identity",
            "Connection": "close"
        })
        # GitHub-hosted runners have intermittently received an empty HTTP 200
        # from Binance edge hosts. Retry that specific transient response once
        # on the same host, then fail over to the other official USD-M hosts.
        for attempt in range(2):
            try:
                with urllib.request.urlopen(req, timeout=timeout) as response:
                    raw = response.read()
                    if not raw.strip():
                        raise ValueError("HTTP 200 with empty response body")
                    data = json.loads(raw.decode("utf-8"))
                    if isinstance(data, dict) and "code" in data and "msg" in data:
                        raise RuntimeError(str(data))
                    BASE = host
                    return data
            except urllib.error.HTTPError as exc:
                try:
                    body = exc.read(180).decode("utf-8", errors="replace")
                except Exception:
                    body = ""
                errors.append(f"{host}: HTTP {exc.code}: {body[:180]}")
                # HTTP 451 is a policy/eligibility restriction, not a transient
                # edge failure. Trying sibling hosts cannot fix it and only
                # wastes the scheduled runner window; preserve the exact cause.
                if exc.code in (400, 401, 418, 451):
                    break
                # Retry only transient gateway/rate-limit responses once.
                if attempt == 0 and exc.code in (429, 500, 502, 503, 504):
                    time.sleep(0.25)
                    continue
                break
            except Exception as exc:
                errors.append(f"{host}: {type(exc).__name__}: {str(exc)[:180]}")
                if attempt == 0 and isinstance(exc, (ValueError, TimeoutError, urllib.error.URLError)):
                    time.sleep(0.25)
                    continue
                break
    raise RuntimeError("Binance USD-M REST unavailable; archive fallback required: " + " | ".join(errors))


def safe_fetch(path, params=None):
    started = time.time()
    try:
        return {"ok": True, "data": request_json(path, params),
                "latency_ms": round((time.time()-started)*1000)}
    except Exception as exc:
        return {"ok": False, "error": str(exc),
                "latency_ms": round((time.time()-started)*1000)}


def normalized_order_book_imbalance(bids, asks, depth=20):
    bid = sum(float(x[0]) * float(x[1]) for x in bids[:depth])
    ask = sum(float(x[0]) * float(x[1]) for x in asks[:depth])
    total = bid + ask
    return round((bid - ask) / total, 6) if total else None


def _archive_rows(url):
    """Read a Binance official public-data ZIP and return its USD-M kline rows."""
    req = urllib.request.Request(url, headers={"User-Agent": "BTC-Signal-Pro-Elite/6.1"})
    with urllib.request.urlopen(req, timeout=45) as response:
        payload = response.read()
    if not payload:
        raise ValueError("Empty Binance Vision archive: " + url)
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        bad = archive.testzip()
        if bad:
            raise ValueError("Corrupt archive member: " + bad)
        names = [name for name in archive.namelist() if name.lower().endswith(".csv")]
        if not names:
            raise ValueError("No CSV member in Binance Vision archive: " + url)
        with archive.open(names[0]) as stream:
            text_stream = io.TextIOWrapper(stream, encoding="utf-8")
            result = []
            for row in csv.reader(text_stream):
                if not row or len(row) < 11:
                    continue
                try:
                    stamp = int(row[0])
                    values = [float(row[i]) for i in (1, 2, 3, 4, 5, 7, 9, 10)]
                    trades = int(float(row[8]))
                except (ValueError, TypeError):
                    # Futures archives may include a column header.
                    continue
                result.append({
                    "time": stamp, "open": values[0], "high": values[1],
                    "low": values[2], "close": values[3], "volume": values[4],
                    "close_time": int(row[6]), "quote_volume": values[5],
                    "trades": trades, "taker_buy_base": values[6],
                    "taker_buy_quote": values[7]
                })
    return result


def _historical_15m_archive(symbol, start_ms, end_ms):
    """Official Binance Vision USD-M Futures archive fallback; never uses Spot."""
    start_date = datetime.fromtimestamp(start_ms / 1000, timezone.utc).date()
    # end_ms is exclusive; include the date containing the last requested candle.
    end_date = datetime.fromtimestamp((end_ms - 1) / 1000, timezone.utc).date()
    month_cursor = start_date.replace(day=1)
    rows = []
    while month_cursor <= end_date:
        last_day = calendar.monthrange(month_cursor.year, month_cursor.month)[1]
        next_month = (month_cursor.replace(day=28) + timedelta(days=4)).replace(day=1)
        monthly_url = (
            "https://data.binance.vision/data/futures/um/monthly/klines/"
            f"{symbol}/15m/{symbol}-15m-{month_cursor.year:04d}-{month_cursor.month:02d}.zip"
        )
        month_rows = None
        if next_month <= end_date:
            try:
                month_rows = _archive_rows(monthly_url)
            except Exception:
                month_rows = None
        if month_rows is not None:
            rows.extend(x for x in month_rows if start_ms <= x["time"] < end_ms)
        else:
            day = max(start_date, month_cursor)
            day_end = min(end_date + timedelta(days=1), next_month)
            while day < day_end:
                daily_url = (
                    "https://data.binance.vision/data/futures/um/daily/klines/"
                    f"{symbol}/15m/{symbol}-15m-{day.isoformat()}.zip"
                )
                daily_rows = _archive_rows(daily_url)
                rows.extend(x for x in daily_rows if start_ms <= x["time"] < end_ms)
                day += timedelta(days=1)
                time.sleep(0.025)
        month_cursor = next_month
    unique = {x["time"]: x for x in rows}
    return [unique[k] for k in sorted(unique)]


def _historical_15m(symbol, start_ms, end_ms):
    """Fetch native 15m USD-M Futures candles; fall back to Binance's official archive."""
    try:
        rows, cursor_end = [], end_ms - 1
        while cursor_end >= start_ms:
            raw = request_json("/fapi/v1/klines", {
                "symbol": symbol, "interval": "15m",
                "endTime": cursor_end, "limit": 1000
            })
            if not isinstance(raw, list) or not raw:
                break
            parsed = []
            for r in raw:
                stamp = int(r[0])
                if start_ms <= stamp < end_ms and int(r[6]) < end_ms:
                    parsed.append({
                        "time": stamp, "open": float(r[1]), "high": float(r[2]),
                        "low": float(r[3]), "close": float(r[4]), "volume": float(r[5]),
                        "close_time": int(r[6]), "quote_volume": float(r[7]),
                        "trades": int(r[8]), "taker_buy_base": float(r[9]),
                        "taker_buy_quote": float(r[10])
                    })
            rows.extend(parsed)
            oldest = int(raw[0][0])
            next_end = oldest - 1
            if next_end >= cursor_end:
                raise RuntimeError(symbol + ": backwards 15m pagination did not advance")
            cursor_end = next_end
            time.sleep(0.08)
        unique = {x["time"]: x for x in rows}
        native = [unique[k] for k in sorted(unique)]
        if native:
            return native, "BINANCE_USDM_FUTURES_REST"
        raise RuntimeError("REST returned no 15m candles in requested range")
    except Exception as rest_error:
        try:
            archived = _historical_15m_archive(symbol, start_ms, end_ms)
            if archived:
                return archived, "BINANCE_VISION_OFFICIAL_USDM_ARCHIVE"
            raise RuntimeError("official archive returned no rows")
        except Exception as archive_error:
            raise RuntimeError(
                "REST failed (" + str(rest_error)[:220] +
                "); official Binance USD-M archive failed (" + str(archive_error)[:220] + ")"
            ) from archive_error


def _aggregate_utc_15m(rows, count, timeframe):
    """Aggregate only complete UTC-aligned groups of native 15m candles."""
    result = []
    group_ms = count * FIFTEEN_MINUTES_MS
    for offset in range(0, len(rows), count):
        group = rows[offset:offset + count]
        if len(group) != count:
            continue
        first = group[0]["time"]
        if first % group_ms:
            continue
        if any(group[i]["time"] != first + i * FIFTEEN_MINUTES_MS for i in range(count)):
            continue
        result.append({
            "time": first, "open": group[0]["open"],
            "high": max(x["high"] for x in group),
            "low": min(x["low"] for x in group), "close": group[-1]["close"],
            "volume": sum(x["volume"] for x in group),
            "quote_volume": sum(x["quote_volume"] for x in group),
            "trades": sum(x["trades"] for x in group),
            "taker_buy_base": sum(x["taker_buy_base"] for x in group),
            "taker_buy_quote": sum(x["taker_buy_quote"] for x in group),
            "source_candles": count, "timeframe": timeframe
        })
    return result


def _collect_symbol_history(symbol, start_ms, end_ms):
    native, candle_source = _historical_15m(symbol, start_ms, end_ms)
    expected = list(range(start_ms, end_ms, FIFTEEN_MINUTES_MS))
    actual = [x["time"] for x in native]
    if actual != expected:
        raise ValueError(symbol + ": incomplete 15m history; expected " +
                         str(len(expected)) + " got " + str(len(actual)))
    four_hour = _aggregate_utc_15m(native, 16, "4h")
    daily = _aggregate_utc_15m(native, 96, "1d")
    return {
        "symbol": symbol, "market_type": "BINANCE_USDM_FUTURES",
        "candle_source": candle_source,
        "timeframes": {
            "15m": {"ok": True, "candles": native,
                    "age_seconds": max(0, int(time.time()*1000-native[-1]["time"])//1000)},
            "4h": {"ok": True, "candles": four_hour,
                   "age_seconds": max(0, int(time.time()*1000-four_hour[-1]["time"])//1000)},
            "1d": {"ok": True, "candles": daily,
                   "age_seconds": max(0, int(time.time()*1000-daily[-1]["time"])//1000)}
        },
        "counts": {"15m": len(native), "4h": len(four_hour), "1d": len(daily)}
    }


def collect():
    """Collect five USD-M perpetuals; 4H/1D are strictly UTC aggregates of 15m."""
    generated = datetime.now(timezone.utc)
    # Stop at the opening time of the currently forming 15m candle. This keeps
    # every candle in the dataset closed while still collecting today's live
    # completed candles; UTC 4H/1D aggregates discard incomplete groups below.
    now_ms = int(generated.timestamp() * 1000)
    end_ms = (now_ms // FIFTEEN_MINUTES_MS) * FIFTEEN_MINUTES_MS
    end_day = datetime.fromtimestamp(end_ms / 1000, timezone.utc).date()
    start_day = end_day - timedelta(days=220)
    start_ms = int(datetime(start_day.year, start_day.month, start_day.day,
                            tzinfo=timezone.utc).timestamp() * 1000)
    collected, errors = {}, {}
    for symbol in SYMBOLS:
        try:
            collected[symbol] = _collect_symbol_history(symbol, start_ms, end_ms)
        except Exception as exc:
            errors[symbol] = str(exc)

    # Binance Vision daily archives can lag during the current UTC day. If
    # any symbol cannot complete the live-to-now range (for example REST is
    # region-blocked and today's archive has not been published), retry ALL
    # five symbols to the same previous UTC midnight. This preserves a
    # consistent cross-coin historical window and allows research to run.
    # The resulting snapshot remains DEGRADED/stale and must not authorize
    # a directional live signal.
    archive_fallback_used = False
    if errors and end_ms > start_ms:
        fallback_end_ms = int(datetime(end_day.year, end_day.month, end_day.day,
                                       tzinfo=timezone.utc).timestamp() * 1000)
        if fallback_end_ms > start_ms and fallback_end_ms < end_ms:
            fallback_collected, fallback_errors = {}, {}
            for symbol in SYMBOLS:
                try:
                    fallback_collected[symbol] = _collect_symbol_history(
                        symbol, start_ms, fallback_end_ms)
                except Exception as exc:
                    fallback_errors[symbol] = str(exc)
            if not fallback_errors:
                collected, errors = fallback_collected, {}
                end_ms = fallback_end_ms
                archive_fallback_used = True
            else:
                errors = fallback_errors

    primary = collected.get("BTCUSDT")
    if primary is None:
        raise RuntimeError("BTCUSDT primary history unavailable: " + errors.get("BTCUSDT", "unknown"))
    result = {
        "system": "BTC Signal Pro Elite Five Coin Futures Data Engine",
        "version": "6.1-five-coin-15m-native-utc-aggregates",
        "symbol": "BTCUSDT", "market_type": "BINANCE_USDM_FUTURES",
        "exchange": "Binance", "generated_at": generated.isoformat(),
        "source": "Binance USD-M Futures native 15m; official Binance Vision archive fallback",
        "rest_api_base": BASE, "symbols": collected, "symbol_errors": errors,
        "candle_source_by_symbol": {s: item["candle_source"] for s, item in collected.items()},
        "timeframes": primary["timeframes"], "feeds": {}, "data_quality": {}
    }
    result["feeds"]["mark_price_funding"] = safe_fetch(
        "/fapi/v1/premiumIndex", {"symbol": "BTCUSDT"})
    result["feeds"]["open_interest_current"] = safe_fetch(
        "/fapi/v1/openInterest", {"symbol": "BTCUSDT"})
    result["feeds"]["open_interest_history_15m"] = safe_fetch(
        "/futures/data/openInterestHist", {"symbol": "BTCUSDT", "period": "15m", "limit": 30})
    result["feeds"]["taker_flow_15m"] = safe_fetch(
        "/futures/data/takerlongshortRatio", {"symbol": "BTCUSDT", "period": "15m", "limit": 30})
    result["feeds"]["order_book"] = safe_fetch(
        "/fapi/v1/depth", {"symbol": "BTCUSDT", "limit": 100})
    result["feeds"]["recent_agg_trades"] = safe_fetch(
        "/fapi/v1/aggTrades", {"symbol": "BTCUSDT", "limit": 1000})
    result["feeds"]["funding_history"] = safe_fetch(
        "/fapi/v1/fundingRate", {"symbol": "BTCUSDT", "limit": 10})
    trades = result["feeds"]["recent_agg_trades"]
    if trades["ok"] and isinstance(trades["data"], list):
        buy_qty = sell_qty = 0.0
        for trade in trades["data"]:
            qty = float(trade.get("q", 0))
            if trade.get("m") is True:
                sell_qty += qty
            else:
                buy_qty += qty
        result["derived"] = {
            "cvd_base": round(buy_qty-sell_qty, 8),
            "aggressive_buy_base": round(buy_qty, 8),
            "aggressive_sell_base": round(sell_qty, 8),
            "trade_count": len(trades["data"]),
            "cvd_note": "Rolling snapshot from latest 1000 aggregate trades."
        }
    else:
        result["derived"] = {"cvd_base": None, "note": "Aggregate trade feed unavailable."}
    book = result["feeds"]["order_book"]
    if book["ok"] and isinstance(book["data"], dict):
        bids, asks = book["data"].get("bids", []), book["data"].get("asks", [])
        result["derived"]["order_book_imbalance"] = normalized_order_book_imbalance(bids, asks, depth=20)
        result["derived"]["order_book_imbalance_method"] = "Top-20 visible quote-notional depth."
    result["feeds"]["liquidations"] = {
        "ok": False, "status": "not_collected",
        "reason": "Live force-order WebSocket collector is separate."
    }
    age_limits = {"15m": 1800, "4h": 28800, "1d": 172800}
    fresh = {}
    for symbol in SYMBOLS:
        item = collected.get(symbol)
        fresh[symbol] = bool(item and all(
            item["timeframes"][tf]["ok"] and
            item["timeframes"][tf]["age_seconds"] <= age_limits[tf]
            for tf in TIMEFRAMES))
    history_coverage_ok = len(collected) == len(SYMBOLS) and all(
        all(item.get("timeframes", {}).get(tf, {}).get("ok") is True
            and item.get("counts", {}).get(tf, 0) > 0 for tf in TIMEFRAMES)
        for item in collected.values())
    all_symbols_fresh = history_coverage_ok and all(fresh.values())
    result["data_quality"] = {
        "core_timeframes_ok": history_coverage_ok, "history_coverage_ok": history_coverage_ok,
        "all_symbols_fresh": all_symbols_fresh, "futures_only": True,
        "status": "HEALTHY" if all_symbols_fresh else "DEGRADED",
        "required_symbols": list(SYMBOLS), "symbol_freshness": fresh,
        "timeframes_used": list(TIMEFRAMES),
        "candle_strategy_inputs": list(TIMEFRAMES), "warnings": []
    }
    if errors:
        result["data_quality"]["warnings"].append("Incomplete coin coverage: " + json.dumps(errors))
    if archive_fallback_used:
        result["data_quality"]["warnings"].append(
            "Current UTC day unavailable; all five symbols were consistently truncated "
            "to the previous UTC midnight. Historical research may run, but live signals "
            "must remain WAIT until fresh native 15m data is restored."
        )
    if not all_symbols_fresh:
        result["data_quality"]["warnings"].append("One or more required coins/timeframes are missing or not live-fresh.")
    # Preserve public endpoint failure details so a green workflow cannot hide
    # regional blocks, rate limits, timeouts, or malformed/empty responses.
    result["data_quality"]["feed_diagnostics"] = {
        key: {
            "ok": bool(feed.get("ok")),
            "latency_ms": feed.get("latency_ms"),
            "error": str(feed.get("error", ""))[:300] if not feed.get("ok") else None
        }
        for key, feed in result["feeds"].items() if key != "liquidations"
    }
    for key, feed in result["feeds"].items():
        if key != "liquidations" and not feed.get("ok"):
            detail = str(feed.get("error", "unknown error"))[:240]
            result["data_quality"]["warnings"].append(key + " feed unavailable: " + detail)
    return result



def normalize_bybit_account_ratio(rows):
    """Normalize Bybit long/short account positioning; not a candle or taker-flow feed."""
    normalized = []
    for row in rows or []:
        long_ratio = float(row.get("buyRatio", 0) or 0)
        short_ratio = float(row.get("sellRatio", 0) or 0)
        normalized.append({
            "long_short_account_ratio": long_ratio / short_ratio if short_ratio > 0 else None,
            "long_account_ratio": long_ratio,
            "short_account_ratio": short_ratio,
            "timestamp": row.get("timestamp")
        })
    return normalized

def main():
    payload = collect()
    with open(OUT, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, indent=2)
    summary = {
        "status": payload["data_quality"]["status"],
        "symbols": {s: payload["symbols"].get(s, {}).get("counts") for s in SYMBOLS},
        "timeframes": list(TIMEFRAMES),
        "feeds": {k: v.get("ok", False) for k, v in payload["feeds"].items()},
        "generated_at": payload["generated_at"]
    }
    print(json.dumps(summary, indent=2))
    if not payload["data_quality"]["history_coverage_ok"]:
        raise SystemExit("Required five-coin Futures history is incomplete; refusing to publish partial coin coverage.")
    if payload["data_quality"]["status"] != "HEALTHY":
        print("WARNING: historical data is complete but not live-fresh; downstream directional signals must remain WAIT.")


if __name__ == "__main__":
    main()
