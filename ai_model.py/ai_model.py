#!/usr/bin/env python3
"""
BTC Signal Pro Elite - Advanced Multi-Timeframe ML Engine.
Public exchange OHLCV only; no API keys and no orders are placed.
"""
import bisect
import csv
import io
import zipfile
import calendar
import json
import math
import email.utils
import xml.etree.ElementTree as ET
import time
import urllib.request
import urllib.parse
from datetime import datetime, timezone, timedelta

SYMBOL = "BTC/USDT"
DATA_SOURCE = "Binance USD-M Futures public klines"
INTERVALS = {"5m": 5, "15m": 15, "1h": 60, "4h": 240, "1d": 1440}
FUTURE_CANDLES = 3
MOVE_THRESHOLD = 0.0005
OUTPUT_FILE = "ai_result.json"
MODEL_BUNDLE_FILE = "ai_model_bundle.json"
CLASSES = ("SHORT", "WAIT", "LONG")
FEATURE_VERSION = "causal-context-v3-macd"


def get_binance_data(interval):
    """Load historical Binance USD-M Futures monthly kline archives only."""
    now = datetime.now(timezone.utc)
    months = {"5m": 2, "15m": 3, "1h": 4, "4h": 8, "1d": 15}[interval]
    candles_by_time = {}
    year, month = now.year, now.month
    for _ in range(months):
        last_day = calendar.monthrange(year, month)[1]
        month_tag = f"{year}-{month:02d}"
        url = (
            "https://data.binance.vision/data/futures/um/monthly/klines/"
            f"BTCUSDT/{interval}/BTCUSDT-{interval}-{month_tag}.zip"
        )
        request = urllib.request.Request(
            url, headers={"User-Agent": "BTC-Signal-Pro-Elite/4.3"}
        )
        try:
            with urllib.request.urlopen(request, timeout=45) as response:
                archive = zipfile.ZipFile(io.BytesIO(response.read()))
            with archive.open(archive.namelist()[0]) as csv_file:
                reader = csv.reader(io.TextIOWrapper(csv_file, encoding="utf-8"))
                for row in reader:
                    if not row or not row[0].isdigit():
                        continue
                    timestamp = int(row[0])
                    close_time = int(row[6]) if len(row) > 6 else timestamp
                    if close_time >= int(now.timestamp() * 1000):
                        continue
                    candles_by_time[timestamp] = {
                        "time": timestamp, "open": float(row[1]),
                        "high": float(row[2]), "low": float(row[3]),
                        "close": float(row[4]), "volume": float(row[5]),
                        "taker_buy_volume": float(row[9]) if len(row) > 9 else None
                    }
        except Exception as exc:
            # The current month's archive may not yet be published; older months
            # are still required to reach the minimum training history.
            print(f"Futures archive unavailable for {month_tag}: {exc}")
        month -= 1
        if month == 0:
            month, year = 12, year - 1
    # Monthly archives can lag during the current month. Always merge the
    # latest public USD-M Futures REST candles so forecasts use current data.
    recent_url = (
        "https://fapi.binance.com/fapi/v1/klines?"
        f"symbol=BTCUSDT&interval={interval}&limit=1500"
    )
    recent_request = urllib.request.Request(
        recent_url, headers={"User-Agent": "BTC-Signal-Pro-Elite/5.0"}
    )
    try:
        with urllib.request.urlopen(recent_request, timeout=30) as response:
            recent_rows = json.loads(response.read().decode("utf-8"))
        if not isinstance(recent_rows, list):
            raise ValueError(f"Unexpected Binance Futures klines response: {recent_rows}")
        for row in recent_rows:
            timestamp = int(row[0])
            close_time = int(row[6])
            if close_time >= int(now.timestamp() * 1000):
                continue
            candles_by_time[timestamp] = {
                "time": timestamp, "open": float(row[1]),
                "high": float(row[2]), "low": float(row[3]),
                "close": float(row[4]), "volume": float(row[5]),
                "taker_buy_volume": float(row[9]) if len(row) > 9 else None
            }
    except Exception as exc:
        print(f"Latest Binance Futures REST candles unavailable for {interval}: {exc}")
    candles = [candles_by_time[t] for t in sorted(candles_by_time)]
    if len(candles) < 210:
        raise ValueError(
            f"Insufficient Binance USD-M Futures candles for {interval}: {len(candles)}"
        )
    max_age_ms = max(15 * 60 * 1000, INTERVALS[interval] * 60 * 1000 * 2)
    age_ms = int(now.timestamp() * 1000) - candles[-1]["time"]
    if age_ms > max_age_ms:
        raise ValueError(
            f"STALE DATA BLOCK: latest {interval} Futures candle is "
            f"{age_ms / 60000:.1f} minutes old; maximum allowed is {max_age_ms / 60000:.1f} minutes"
        )
    return candles

def get_binance_spot_data(interval):
    # Public Binance Spot klines are a fallback when Futures is region-blocked.
    candles_by_time = {}
    end_time = None
    for _ in range(3):
        query = f"symbol=BTCUSDT&interval={interval}&limit=1000"
        if end_time is not None:
            query += f"&endTime={end_time}"
        url = "https://api.binance.com/api/v3/klines?" + query
        request = urllib.request.Request(
            url, headers={"User-Agent": "BTC-Signal-Pro-Elite/3.1"}
        )
        with urllib.request.urlopen(request, timeout=30) as response:
            rows = json.loads(response.read().decode("utf-8"))
        if not isinstance(rows, list) or not rows:
            break
        for row in rows:
            candles_by_time[int(row[0])] = {
                "time": int(row[0]), "open": float(row[1]),
                "high": float(row[2]), "low": float(row[3]),
                "close": float(row[4]), "volume": float(row[5])
            }
        oldest = min(int(row[0]) for row in rows)
        if len(rows) < 1000 or oldest <= 0:
            break
        end_time = oldest - 1
    candles = [candles_by_time[t] for t in sorted(candles_by_time)]
    candles = candles[:-1]  # discard the currently forming candle
    if len(candles) < 210:
        raise ValueError(f"Not enough completed Binance Spot {interval} candles: {len(candles)}")
    return candles


def get_coinbase_data(granularity_seconds, max_candles):
    # Coinbase Exchange public candles: max 300 buckets per request, no API key.
    candles_by_time = {}
    remaining = max_candles
    end_time = int(datetime.now(timezone.utc).timestamp())
    while remaining > 0:
        batch = min(300, remaining)
        start_time = end_time - (batch - 1) * granularity_seconds
        start_iso = datetime.fromtimestamp(start_time, timezone.utc).isoformat()
        end_iso = datetime.fromtimestamp(end_time, timezone.utc).isoformat()
        url = (
            "https://api.exchange.coinbase.com/products/BTC-USD/candles"
            f"?granularity={granularity_seconds}&start={start_iso}&end={end_iso}"
        )
        request = urllib.request.Request(
            url, headers={"User-Agent": "BTC-Signal-Pro-Elite/3.2", "Accept": "application/json"}
        )
        last_error = None
        for attempt in range(3):
            try:
                with urllib.request.urlopen(request, timeout=30) as response:
                    rows = json.loads(response.read().decode("utf-8"))
                last_error = None
                break
            except Exception as exc:
                last_error = exc
                if attempt < 2:
                    time.sleep(1.5 * (attempt + 1))
        if last_error is not None:
            raise RuntimeError(f"Coinbase candles request failed: {last_error}")
        if not isinstance(rows, list):
            raise ValueError(f"Unexpected Coinbase response: {rows}")
        for row in rows:
            # Coinbase format: [time, low, high, open, close, volume].
            timestamp = int(row[0]) * 1000
            candles_by_time[timestamp] = {
                "time": timestamp, "open": float(row[3]),
                "high": float(row[2]), "low": float(row[1]),
                "close": float(row[4]), "volume": float(row[5])
            }
        remaining -= batch
        end_time = start_time - 1
        if not rows:
            break
    candles = [candles_by_time[t] for t in sorted(candles_by_time)]
    candles = candles[:-1]  # discard the currently forming candle
    if len(candles) < 210:
        raise ValueError(
            f"Not enough completed Coinbase candles at {granularity_seconds}s: {len(candles)}"
        )
    return candles


def aggregate_four_hour(hourly_candles):
    buckets = {}
    for candle in hourly_candles:
        bucket = (candle["time"] // 14_400_000) * 14_400_000
        buckets.setdefault(bucket, []).append(candle)
    result = []
    for bucket in sorted(buckets):
        group = sorted(buckets[bucket], key=lambda item: item["time"])
        if len(group) != 4:
            continue
        result.append({
            "time": bucket, "open": group[0]["open"],
            "high": max(item["high"] for item in group),
            "low": min(item["low"] for item in group),
            "close": group[-1]["close"],
            "volume": sum(item["volume"] for item in group)
        })
    if len(result) < 210:
        raise ValueError(f"Not enough complete Coinbase 4h candles: {len(result)}")
    return result


def get_okx_data(interval):
    """Load completed public OKX BTC-USDT-SWAP perpetual candles without an API key."""
    bar = {"5m": "5m", "15m": "15m", "1h": "1H", "4h": "4H", "1d": "1D"}[interval]
    now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
    candles_by_time = {}
    cursor = None
    # Pull several public history pages so the slow 1d timeframe does not
    # cap the aligned training set at roughly 300 examples.
    # Expand public history so walk-forward validation has enough genuinely
    # out-of-sample opportunities; keep slower timeframes sufficiently deep
    # for EMA-200 and regime context without requesting excessive daily bars.
    # Extend 5m Futures history to 18,000 candles (~62 days) so chronological
    # validation sees more regimes. Slower timeframes retain deep EMA-200 context.
    pages = {"5m": 60, "15m": 24, "1h": 16, "4h": 12, "1d": 8}[interval]
    for _ in range(pages):
        params = {"instId": "BTC-USDT-SWAP", "bar": bar, "limit": "300"}
        if cursor is not None:
            params["after"] = str(cursor)
        url = "https://www.okx.com/api/v5/market/history-candles?" + urllib.parse.urlencode(params)
        request = urllib.request.Request(
            url, headers={"User-Agent": "BTC-Signal-Pro-Elite/5.3", "Accept": "application/json"}
        )
        with urllib.request.urlopen(request, timeout=30) as response:
            payload = json.loads(response.read().decode("utf-8"))
        if payload.get("code") != "0":
            raise RuntimeError("OKX Futures candle API error: " + str(payload.get("code")) + " " + str(payload.get("msg")))
        batch = payload.get("data", [])
        if not batch:
            break
        for row in batch:
            if len(row) < 9 or str(row[8]) != "1":
                continue
            timestamp = int(row[0])
            candles_by_time[timestamp] = {
                "time": timestamp, "open": float(row[1]),
                "high": float(row[2]), "low": float(row[3]),
                "close": float(row[4]),
                # OKX SWAP volCcy (field 6) is base-coin volume; field 5 is contracts.
                "volume": float(row[6] or row[5]),
                "taker_buy_volume": None
            }
        oldest = min(int(row[0]) for row in batch)
        if len(batch) < 300 or oldest <= 0:
            break
        cursor = oldest

    candles = [candles_by_time[t] for t in sorted(candles_by_time)]
    if len(candles) < 210:
        raise ValueError(f"Insufficient completed OKX BTC-USDT-SWAP {interval} candles: {len(candles)}")
    max_age_ms = max(15 * 60 * 1000, INTERVALS[interval] * 60 * 1000 * 2)
    age_ms = now_ms - candles[-1]["time"]
    if age_ms > max_age_ms:
        raise ValueError(
            f"STALE DATA BLOCK: latest OKX {interval} Futures candle is "
            f"{age_ms / 60000:.1f} minutes old; maximum allowed is {max_age_ms / 60000:.1f} minutes"
        )
    return candles


def get_bybit_data(interval):
    """Fetch completed public Bybit BTCUSDT linear perpetual candles; no API key."""
    interval_code = {"5m": "5", "15m": "15", "1h": "60", "4h": "240", "1d": "D"}[interval]
    duration_ms = INTERVALS[interval] * 60_000
    params = urllib.parse.urlencode({
        "category": "linear", "symbol": "BTCUSDT",
        "interval": interval_code, "limit": "1000"
    })
    request = urllib.request.Request(
        "https://api.bybit.com/v5/market/kline?" + params,
        headers={"User-Agent": "BTC-Signal-Pro-Elite/7.0", "Accept": "application/json"}
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        payload = json.loads(response.read().decode("utf-8"))
    if payload.get("retCode") != 0:
        raise RuntimeError("Bybit Futures API error: " + str(payload.get("retCode")) + " " + str(payload.get("retMsg")))
    now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
    rows = []
    for row in payload.get("result", {}).get("list", []):
        stamp = int(row[0])
        if stamp + duration_ms > now_ms:
            continue
        rows.append({
            "time": stamp, "open": float(row[1]), "high": float(row[2]),
            "low": float(row[3]), "close": float(row[4]), "volume": float(row[5]),
            "taker_buy_volume": None
        })
    rows.sort(key=lambda item: item["time"])
    if len(rows) < 210:
        raise ValueError(f"Insufficient completed Bybit BTCUSDT linear Futures candles for {interval}: {len(rows)}")
    age_ms = now_ms - rows[-1]["time"]
    max_age_ms = max(15 * 60_000, duration_ms * 2)
    if age_ms > max_age_ms:
        raise ValueError(f"STALE DATA BLOCK: latest Bybit {interval} Futures candle is {age_ms / 60_000:.1f} minutes old")
    return rows


def get_kraken_data(interval_minutes):
    # Geographic restrictions can block Binance Futures API requests on CI runners.
    url = f"https://api.kraken.com/0/public/OHLC?pair=XBTUSD&interval={interval_minutes}"
    request = urllib.request.Request(url, headers={"User-Agent": "BTC-Signal-Pro-Elite/3.0"})
    with urllib.request.urlopen(request, timeout=30) as response:
        raw = json.loads(response.read().decode("utf-8"))
    if raw.get("error"):
        raise RuntimeError("Kraken API error: " + ", ".join(raw["error"]))
    result = raw.get("result", {})
    pair_key = next((key for key in result if key != "last"), None)
    if pair_key is None:
        raise ValueError(f"Kraken returned no BTC/USD candles for {interval_minutes}m.")
    candles = [{
        "time": int(float(row[0]) * 1000), "open": float(row[1]),
        "high": float(row[2]), "low": float(row[3]),
        "close": float(row[4]), "volume": float(row[6])
    } for row in result[pair_key]]
    candles = candles[:-1]
    if len(candles) < 210:
        raise ValueError(f"Not enough completed Kraken {interval_minutes}m candles: {len(candles)}")
    return candles


def ema(values, period):
    if not values:
        return []
    alpha = 2.0 / (period + 1.0)
    out = [values[0]]
    for value in values[1:]:
        out.append(alpha * value + (1.0 - alpha) * out[-1])
    return out


def rsi(values, period=14):
    if len(values) <= period:
        return 50.0
    gains, losses = [], []
    for a, b in zip(values[:-1], values[1:]):
        change = b - a
        gains.append(max(change, 0.0))
        losses.append(max(-change, 0.0))
    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period
    for i in range(period, len(gains)):
        avg_gain = (avg_gain * (period - 1) + gains[i]) / period
        avg_loss = (avg_loss * (period - 1) + losses[i]) / period
    if avg_loss <= 1e-15:
        return 100.0 if avg_gain > 1e-15 else 50.0
    return 100.0 - 100.0 / (1.0 + avg_gain / avg_loss)


def safe_return(values, period):
    if len(values) <= period or values[-1 - period] == 0:
        return 0.0
    return values[-1] / values[-1 - period] - 1.0


def candle_features(candles, index):
    subset = candles[:index + 1]
    closes = [c["close"] for c in subset]
    volumes = [c["volume"] for c in subset]
    c = candles[index]
    price = c["close"]
    if price <= 0 or len(closes) < 200:
        return None
    e9, e21, e50, e200 = (ema(closes, p)[-1] for p in (9, 21, 50, 200))
    avg_vol = sum(volumes[-20:]) / min(20, len(volumes))
    span = max(c["high"] - c["low"], 0.0)
    return [
        safe_return(closes, 1), safe_return(closes, 3),
        safe_return(closes, 6), safe_return(closes, 12),
        safe_return(closes, 24), rsi(closes) / 100.0,
        e9 / e21 - 1.0 if e21 else 0.0,
        e21 / e50 - 1.0 if e50 else 0.0,
        e50 / e200 - 1.0 if e200 else 0.0,
        price / e200 - 1.0 if e200 else 0.0,
        min(c["volume"] / avg_vol, 5.0) if avg_vol > 0 else 1.0,
        span / price, (c["close"] - c["open"]) / price,
        (c["close"] - c["low"]) / span if span > 0 else 0.5
    ]


def latest_closed_index(candles, timestamp, interval_minutes):
    cutoff = timestamp - interval_minutes * 60_000
    times = [c["time"] for c in candles]
    return bisect.bisect_right(times, cutoff) - 1


def precompute_candle_features(candles):
    # Calculate indicators once per candle instead of recalculating the full
    # history for every training row. This makes longer 5m history practical.
    n = len(candles)
    closes = [c["close"] for c in candles]
    volumes = [c["volume"] for c in candles]
    ema_periods = (9, 12, 21, 26, 50, 200)
    ema_series = {}
    for period in ema_periods:
        alpha = 2.0 / (period + 1.0)
        values = [closes[0]]
        for price in closes[1:]:
            values.append(alpha * price + (1.0 - alpha) * values[-1])
        ema_series[period] = values

    # MACD is calculated causally from completed closes only. Keeping both
    # the normalized MACD line and histogram gives the model momentum and
    # momentum-change context without leaking future candles.
    macd_line = [ema_series[12][i] - ema_series[26][i] for i in range(n)]
    macd_signal = [macd_line[0]] * n
    signal_alpha = 2.0 / 10.0
    for i in range(1, n):
        macd_signal[i] = signal_alpha * macd_line[i] + (1.0 - signal_alpha) * macd_signal[i - 1]

    rsi_values = [50.0] * n
    if n > 14:
        changes = [closes[i] - closes[i - 1] for i in range(1, n)]
        avg_gain = sum(max(v, 0.0) for v in changes[:14]) / 14.0
        avg_loss = sum(max(-v, 0.0) for v in changes[:14]) / 14.0
        def rsi_value(gain, loss):
            if loss <= 1e-15:
                return 100.0 if gain > 1e-15 else 50.0
            return 100.0 - 100.0 / (1.0 + gain / loss)
        rsi_values[14] = rsi_value(avg_gain, avg_loss)
        for i in range(15, n):
            change = changes[i - 1]
            avg_gain = (avg_gain * 13.0 + max(change, 0.0)) / 14.0
            avg_loss = (avg_loss * 13.0 + max(-change, 0.0)) / 14.0
            rsi_values[i] = rsi_value(avg_gain, avg_loss)

    result = [None] * n
    volume_sum = 0.0
    for i, candle in enumerate(candles):
        volume_sum += volumes[i]
        if i >= 20:
            volume_sum -= volumes[i - 20]
        if i < 199:
            continue
        price = closes[i]
        if price <= 0:
            continue
        e9, e21 = ema_series[9][i], ema_series[21][i]
        e50, e200 = ema_series[50][i], ema_series[200][i]
        avg_vol = volume_sum / min(i + 1, 20)
        span = max(candle["high"] - candle["low"], 0.0)
        def ret(period):
            return closes[i] / closes[i - period] - 1.0 if i >= period and closes[i - period] else 0.0
        # Causal market context: this candle and prior candles only.
        recent20 = candles[max(0, i - 19):i + 1]
        recent14 = candles[max(0, i - 13):i + 1]
        range_high = max(item["high"] for item in recent20)
        range_low = min(item["low"] for item in recent20)
        rolling_range = max(range_high - range_low, 1e-12)
        true_ranges = []
        for k, item in enumerate(recent14):
            previous_close = candles[max(0, i - 13 + k - 1)]["close"]
            true_ranges.append(max(item["high"] - item["low"],
                                   abs(item["high"] - previous_close),
                                   abs(item["low"] - previous_close)))
        atr_pct = (sum(true_ranges) / max(1, len(true_ranges))) / price
        body = abs(candle["close"] - candle["open"])
        upper_wick = max(0.0, candle["high"] - max(candle["open"], candle["close"]))
        lower_wick = max(0.0, min(candle["open"], candle["close"]) - candle["low"])
        def realized_vol(period):
            start = max(1, i - period + 1)
            changes = [math.log(closes[k] / closes[k - 1]) for k in range(start, i + 1)
                       if closes[k] > 0 and closes[k - 1] > 0]
            if len(changes) < 2:
                return 0.0
            mean = sum(changes) / len(changes)
            return math.sqrt(sum((value - mean) ** 2 for value in changes) / len(changes))
        prior_volume = sum(volumes[max(0, i - 19):i + 1]) / min(20, i + 1)
        recent_volume = sum(volumes[max(0, i - 4):i + 1]) / min(5, i + 1)
        context = [
            atr_pct, rolling_range / price, (price - range_low) / rolling_range,
            body / span if span > 0 else 0.0,
            upper_wick / span if span > 0 else 0.0,
            lower_wick / span if span > 0 else 0.0,
            realized_vol(12), realized_vol(24),
            recent_volume / prior_volume - 1.0 if prior_volume > 0 else 0.0,
            macd_line[i] / price,
            (macd_line[i] - macd_signal[i]) / price,
            (rsi_values[i] - rsi_values[max(14, i - 3)]) / 100.0
        ]
        result[i] = [
            ret(1), ret(3), ret(6), ret(12), ret(24), rsi_values[i] / 100.0,
            e9 / e21 - 1.0 if e21 else 0.0,
            e21 / e50 - 1.0 if e50 else 0.0,
            e50 / e200 - 1.0 if e200 else 0.0,
            price / e200 - 1.0 if e200 else 0.0,
            min(volumes[i] / avg_vol, 5.0) if avg_vol > 0 else 1.0,
            span / price, (candle["close"] - candle["open"]) / price,
            (candle["close"] - candle["low"]) / span if span > 0 else 0.5
        ] + context
    return result


def combined_features(data, base_index, prepared):
    base = data["5m"]
    timestamp = base[base_index]["time"]
    features = prepared["5m"][base_index]
    if features is None:
        return None
    features = list(features)
    for tf in ("15m", "1h", "4h", "1d"):
        idx = latest_closed_index(data[tf], timestamp, INTERVALS[tf])
        if idx < 199:
            return None
        values = prepared[tf][idx]
        if values is None:
            return None
        features.extend([
            values[0], values[2], values[5], values[6],
            values[7], values[8], values[9], values[10]
        ])
        features.extend(values[14:])
    return features


def adaptive_move_threshold(candles, index, horizon_candles=FUTURE_CANDLES):
    """Use a cost-aware neutral band; only label moves large enough to matter.

    The 15m backtest assumes 0.14% round-trip fees + slippage. A 0.035%
    directional label can therefore be counted as a correct forecast while
    being structurally untradeable after costs. Keep a small 0.04% buffer
    above that estimate, then widen the band further in volatile conditions.
    The calculation uses only candles available at the forecast timestamp.
    """
    price = candles[index]["close"]
    if price <= 0:
        return 0.0018
    atr_pct = candle_atr(candles, index, 14) / price
    horizon_scale = math.sqrt(max(1, horizon_candles) / FUTURE_CANDLES)
    estimated_round_trip_cost = 0.0014
    minimum_edge_buffer = 0.0004
    volatility_band = atr_pct * 0.20 * horizon_scale
    return max(estimated_round_trip_cost + minimum_edge_buffer, volatility_band)


def build_dataset(data, prepared, include_forward_returns=False):
    candles = data["5m"]
    rows, labels, forward_returns = [], [], []
    for i in range(200, len(candles) - FUTURE_CANDLES):
        features = combined_features(data, i, prepared)
        if features is None:
            continue
        move = candles[i + FUTURE_CANDLES]["close"] / candles[i]["close"] - 1.0
        threshold = adaptive_move_threshold(candles, i, FUTURE_CANDLES)
        label = 2 if move > threshold else 0 if move < -threshold else 1
        rows.append(features)
        labels.append(label)
        forward_returns.append(move)
    if include_forward_returns:
        return rows, labels, forward_returns
    return rows, labels


def class_distribution(labels):
    """Return chronological label counts, percentages and training weights."""
    total = len(labels)
    counts = {name: sum(1 for value in labels if value == index)
              for index, name in enumerate(CLASSES)}
    percentages = {
        name: round(count / total * 100.0, 3) if total else 0.0
        for name, count in counts.items()
    }
    weights = {
        name: round(min(2.5, total / (len(CLASSES) * max(1, counts[name]))), 5)
        if total else None
        for name in CLASSES
    }
    return {"samples": total, "counts": counts,
            "percentages": percentages, "balanced_class_weights": weights}


def softmax(scores):
    peak = max(scores)
    exps = [math.exp(max(-40.0, min(40.0, score - peak))) for score in scores]
    total = sum(exps)
    return [value / total for value in exps]


def fit_scaler(rows):
    means, scales = [], []
    for j in range(len(rows[0])):
        column = [row[j] for row in rows]
        mean = sum(column) / len(column)
        variance = sum((value - mean) ** 2 for value in column) / len(column)
        means.append(mean)
        scales.append(math.sqrt(variance) or 1.0)
    return means, scales


def train_model(rows, labels, epochs=140, learning_rate=0.025, l2=0.01):
    means, scales = fit_scaler(rows)
    x = [[(v - means[j]) / scales[j] for j, v in enumerate(row)] for row in rows]
    n, p = len(x), len(x[0])
    # Balanced inverse-frequency weights preserve all three classes.
    # Model 3.3's WAIT down-weight caused near-exclusive SHORT predictions.
    class_counts = [max(1, labels.count(k)) for k in range(len(CLASSES))]
    class_weights = [
        min(2.5, n / (len(CLASSES) * count))
        for count in class_counts
    ]
    # Exponential recency weighting helps the model adapt to changing
    # market regimes while retaining older samples for context.
    recency_half_life = 1800.0
    sample_weights = [
        math.exp(-math.log(2.0) * (n - 1 - i) / recency_half_life)
        for i in range(n)
    ]
    mean_sample_weight = sum(sample_weights) / n
    sample_weights = [value / mean_sample_weight for value in sample_weights]
    weights = [[0.0] * p for _ in CLASSES]
    biases = [0.0] * len(CLASSES)
    for _ in range(epochs):
        grad_w = [[0.0] * p for _ in CLASSES]
        grad_b = [0.0] * len(CLASSES)
        for row, actual, recency_weight in zip(x, labels, sample_weights):
            probs = softmax([
                biases[k] + sum(weights[k][j] * row[j] for j in range(p))
                for k in range(len(CLASSES))
            ])
            for k in range(len(CLASSES)):
                error = (
                    (probs[k] - (1.0 if k == actual else 0.0))
                    * class_weights[actual] * recency_weight
                )
                grad_b[k] += error
                for j in range(p):
                    grad_w[k][j] += error * row[j]
        for k in range(len(CLASSES)):
            biases[k] -= learning_rate * grad_b[k] / n
            for j in range(p):
                weights[k][j] -= learning_rate * (grad_w[k][j] / n + l2 * weights[k][j])
    return {"weights": weights, "biases": biases, "means": means, "scales": scales}


def predict(model, row):
    x = [(value - model["means"][j]) / model["scales"][j] for j, value in enumerate(row)]
    return softmax([
        model["biases"][k] + sum(model["weights"][k][j] * x[j] for j in range(len(x)))
        for k in range(len(CLASSES))
    ])



def train_centroid(rows, labels):
    means, scales = fit_scaler(rows)
    sums = [[0.0] * len(means) for _ in CLASSES]
    counts = [0] * len(CLASSES)
    for row, label in zip(rows, labels):
        counts[label] += 1
        for j, value in enumerate(row): sums[label][j] += (value-means[j])/scales[j]
    centers = [[v/max(1,counts[k]) for v in sums[k]] for k in range(3)]
    return {"means":means,"scales":scales,"centers":centers}

def predict_centroid(model, row):
    x=[(v-model["means"][j])/model["scales"][j] for j,v in enumerate(row)]
    distances=[sum((a-b)**2 for a,b in zip(x,c))/len(x) for c in model["centers"]]
    return softmax([-d/0.08 for d in distances])

def train_stumps(rows, labels, max_stumps=48):
    means,scales=fit_scaler(rows)
    x=[[(v-means[j])/scales[j] for j,v in enumerate(row)] for row in rows]
    n,p=len(x),len(x[0]); majority=max(labels.count(k) for k in range(3))/n
    candidates=[]
    def leaf(indices):
        counts=[1.0,1.0,1.0]
        for i in indices: counts[labels[i]]+=1.0
        total=sum(counts)
        return [v/total for v in counts]
    for j in range(p):
        col=sorted(row[j] for row in x)
        for q in (0.25,0.5,0.75):
            threshold=col[min(n-1,int((n-1)*q))]
            left=[i for i,row in enumerate(x) if row[j]<=threshold]
            right=[i for i,row in enumerate(x) if row[j]>threshold]
            if len(left)<12 or len(right)<12: continue
            lp,rp=leaf(left),leaf(right)
            correct=sum(1 for i in left if labels[i]==max(range(3),key=lambda k:lp[k]))
            correct+=sum(1 for i in right if labels[i]==max(range(3),key=lambda k:rp[k]))
            score=correct/n
            if score>majority+0.005: candidates.append((score,j,threshold,lp,rp))
    candidates.sort(key=lambda z:z[0],reverse=True)
    chosen=candidates[:max_stumps]
    if not chosen:
        global_probs=[(labels.count(k)+1)/(n+3) for k in range(3)]
        chosen=[(majority,0,0.0,global_probs,global_probs)]
    return {"means":means,"scales":scales,"stumps":[{"feature":j,"threshold":t,"left":lp,"right":rp,"weight":max(0.005,score-majority)} for score,j,t,lp,rp in chosen]}

def predict_stumps(model,row):
    x=[(v-model["means"][j])/model["scales"][j] for j,v in enumerate(row)]
    totals=[0.0,0.0,0.0]; weight_sum=0.0
    for stump in model["stumps"]:
        w=stump["weight"]; side=stump["left"] if x[stump["feature"]]<=stump["threshold"] else stump["right"]
        for k in range(3): totals[k]+=w*side[k]
        weight_sum+=w
    return [v/max(weight_sum,1e-9) for v in totals]

def train_ensemble(rows, labels):
    full_model=train_model(rows,labels)
    # Use a genuinely different recent-regime training window; when history
    # is short, do not accidentally duplicate the full-history model.
    recent_window=min(3000,max(200,int(len(rows)*0.65)))
    recent_model=train_model(rows[-recent_window:],labels[-recent_window:])
    centroid_model=train_centroid(rows,labels)
    stump_model=train_stumps(rows,labels)
    return {"full_history":full_model,"recent_regime":recent_model,"centroid":centroid_model,"stumps":stump_model,"recent_window":recent_window}

def predict_ensemble(ensemble,row):
    a=predict(ensemble["full_history"],row)
    b=predict(ensemble["recent_regime"],row)
    c=predict_centroid(ensemble["centroid"],row)
    d=predict_stumps(ensemble["stumps"],row)
    weights = ensemble.get("weights") or {
        "full_history_logistic": 0.35, "recent_regime_logistic": 0.20,
        "nearest_centroid": 0.20, "decision_stumps": 0.25
    }
    components = {"full_history_logistic": a, "recent_regime_logistic": b,
                  "nearest_centroid": c, "decision_stumps": d}
    total = sum(max(0.0, float(weights.get(name, 0.0))) for name in components)
    if total <= 0:
        raise ValueError("Ensemble weights must have a positive total.")
    return [sum(components[name][k] * max(0.0, float(weights.get(name, 0.0)))
                for name in components) / total for k in range(3)]


def classification_metrics(actual, predicted):
    matrix = [[0 for _ in CLASSES] for _ in CLASSES]
    for a, p in zip(actual, predicted):
        matrix[a][p] += 1
    per_class, precisions, recalls, f1s = {}, [], [], []
    for k, name in enumerate(CLASSES):
        tp = matrix[k][k]
        fp = sum(matrix[i][k] for i in range(3) if i != k)
        fn = sum(matrix[k][j] for j in range(3) if j != k)
        precision = tp / (tp + fp) if tp + fp else 0.0
        recall = tp / (tp + fn) if tp + fn else 0.0
        f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
        per_class[name] = {
            "precision": round(precision * 100, 2),
            "recall": round(recall * 100, 2),
            "f1": round(f1 * 100, 2),
            "support": sum(matrix[k])
        }
        precisions.append(precision)
        recalls.append(recall)
        f1s.append(f1)
    accuracy = sum(matrix[i][i] for i in range(3)) / max(1, len(actual))
    return {
        "accuracy": round(accuracy * 100, 2),
        "macro_precision": round(sum(precisions) / 3 * 100, 2),
        "macro_recall": round(sum(recalls) / 3 * 100, 2),
        "macro_f1": round(sum(f1s) / 3 * 100, 2),
        "per_class": per_class,
        "confusion_matrix": matrix
    }


def classify_feature_regime(row):
    # Regime is inferred only from features available at the forecast timestamp.
    slope = row[7] if len(row) > 7 else 0.0
    ema_spread = row[8] if len(row) > 8 else 0.0
    price_vs_ema200 = row[9] if len(row) > 9 else 0.0
    if ema_spread > 0.001 and price_vs_ema200 > 0 and slope > 0:
        return "BULL_TREND"
    if ema_spread < -0.001 and price_vs_ema200 < 0 and slope < 0:
        return "BEAR_TREND"
    if abs(ema_spread) < 0.0015 and abs(slope) < 0.0015:
        return "RANGE_CHOP"
    return "TRANSITION"


def predict_with_wait_threshold(probs, wait_threshold):
    # Keep WAIT as a first-class outcome instead of allowing directional
    # classes to dominate whenever their scores are only marginally higher.
    if probs[1] >= wait_threshold:
        return 1
    return 0 if probs[0] >= probs[2] else 2


def predict_actionable_class(probs, wait_threshold, min_direction_score=0.48, min_margin=0.10):
    """Apply the same confidence and cost-calibrated WAIT rules in tests and live inference."""
    if float(wait_threshold) >= 1.0:
        return 1
    candidate = predict_with_wait_threshold(probs, wait_threshold)
    if candidate == 1:
        return 1
    ordered = sorted((float(value) for value in probs), reverse=True)
    margin = ordered[0] - ordered[1]
    if float(probs[candidate]) < min_direction_score or margin < min_margin:
        return 1
    return candidate


def actionable_block_reason(probs, wait_threshold, min_direction_score=0.48, min_margin=0.10):
    """Return the first explicit WAIT gate that blocks a raw directional candidate."""
    candidate = max(range(len(probs)), key=lambda k: float(probs[k]))
    if candidate == 1:
        return None
    if float(wait_threshold) >= 1.0:
        return "no_qualifying_cost_aware_calibration"
    if float(probs[1]) >= float(wait_threshold):
        return "wait_probability"
    if float(probs[candidate]) < min_direction_score:
        return "direction_confidence"
    ordered = sorted((float(value) for value in probs), reverse=True)
    if ordered[0] - ordered[1] < min_margin:
        return "confidence_margin"
    return None


def cost_aware_threshold_score(probability_rows, forward_returns, start_index,
                               threshold, round_trip_cost_pct=0.14,
                               minimum_trades=20):
    """Evaluate a threshold on a chronological calibration tail, never on its outer test fold."""
    equity = 1.0
    net_returns = []
    next_entry = 0
    for offset, probs in enumerate(probability_rows):
        predicted = predict_actionable_class(probs, threshold)
        if predicted not in (0, 2) or offset < next_entry:
            continue
        move = float(forward_returns[start_index + offset])
        side = 1.0 if predicted == 2 else -1.0
        net_pct = move * side * 100.0 - round_trip_cost_pct
        net_returns.append(net_pct)
        equity *= max(0.0, 1.0 + net_pct / 100.0)
        next_entry = offset + FUTURE_CANDLES
    if len(net_returns) < minimum_trades:
        return None
    return {
        "trades": len(net_returns),
        "average_net_return_pct": sum(net_returns) / len(net_returns),
        "compounded_net_return_pct": (equity - 1.0) * 100.0
    }


def wait_threshold_calibration_report(rows, labels, forward_returns=None,
                                      round_trip_cost_pct=0.14,
                                      minimum_calibration_trades=20):
    """Explain the chronological cost-aware WAIT calibration without weakening it."""
    n = len(rows)
    split = int(n * 0.80)
    calibration_start = split + FUTURE_CANDLES
    if split < 150 or calibration_start >= n - 30:
        return {
            "selected_threshold": 1.0, "status": "WAIT_ONLY_INSUFFICIENT_CALIBRATION_DATA",
            "calibration_samples": max(0, n - calibration_start),
            "minimum_calibration_trades": minimum_calibration_trades,
            "candidates": []
        }
    if forward_returns is None or len(forward_returns) != n:
        return {
            "selected_threshold": 1.0, "status": "WAIT_ONLY_FORWARD_RETURNS_UNAVAILABLE",
            "calibration_samples": n - calibration_start,
            "minimum_calibration_trades": minimum_calibration_trades,
            "candidates": []
        }
    calibration_model = train_ensemble(rows[:split], labels[:split])
    probability_rows = [
        predict_ensemble(calibration_model, row) for row in rows[calibration_start:]
    ]
    candidates = []
    best_threshold = None
    best_score = None
    for step in range(11):
        threshold = round(0.20 + step * 0.05, 2)
        # Score with a one-trade floor so diagnostics can distinguish no
        # opportunities from opportunities that fail sample/return requirements.
        score = cost_aware_threshold_score(
            probability_rows, forward_returns, calibration_start, threshold,
            round_trip_cost_pct, 1
        )
        eligible = bool(
            score is not None
            and score["trades"] >= minimum_calibration_trades
            and score["average_net_return_pct"] > 0
        )
        candidates.append({
            "threshold": threshold,
            "trades": score["trades"] if score else 0,
            "average_net_return_pct": round(score["average_net_return_pct"], 5) if score else None,
            "compounded_net_return_pct": round(score["compounded_net_return_pct"], 5) if score else None,
            "eligible": eligible
        })
        if not eligible:
            continue
        key = (score["compounded_net_return_pct"], score["average_net_return_pct"], score["trades"])
        if best_score is None or key > best_score:
            best_score = key
            best_threshold = threshold
    selected = best_threshold if best_threshold is not None else 1.0
    return {
        "selected_threshold": selected,
        "status": "COST_AWARE_THRESHOLD_SELECTED" if best_threshold is not None else "WAIT_ONLY_NO_QUALIFYING_EDGE",
        "calibration_samples": n - calibration_start,
        "minimum_calibration_trades": minimum_calibration_trades,
        "round_trip_cost_pct": round_trip_cost_pct,
        "candidates": candidates,
        "note": ("Threshold selected only when calibration has the minimum trade count and positive average net return after costs."
                 if best_threshold is not None else
                 "No tested threshold met both the minimum trade count and positive average net return after costs; WAIT-only is retained.")
    }


def tune_wait_threshold(rows, labels, forward_returns=None,
                        round_trip_cost_pct=0.14, minimum_calibration_trades=20):
    # Compatibility wrapper used by walk-forward folds; preserves the same gate.
    return wait_threshold_calibration_report(
        rows, labels, forward_returns, round_trip_cost_pct,
        minimum_calibration_trades
    )["selected_threshold"]


def walk_forward_validate(rows, labels, forward_returns=None, round_trip_cost_pct=0.14):
    n = len(rows)
    if forward_returns is not None and len(forward_returns) != n:
        raise ValueError("Forward-return vector must align exactly with feature rows.")
    backtest_trades = []
    test_size = n // 6
    if test_size < 25:
        raise ValueError("Not enough samples for three walk-forward test windows.")
    actual_all, predicted_all, actionable_all, regime_all, fold_results = [], [], [], [], []
    decision_diagnostics = {
        "raw_argmax_counts": {name: 0 for name in CLASSES},
        "actionable_counts": {name: 0 for name in CLASSES},
        "blocked_by_no_qualifying_calibration": 0,
        "blocked_by_wait_probability": 0,
        "blocked_by_direction_confidence": 0,
        "blocked_by_confidence_margin": 0,
        "directional_candidate_scores": {"SHORT": [], "LONG": []},
        "directional_candidate_margins": {"SHORT": [], "LONG": []}
    }
    baseline_correct = 0
    baseline_total = 0
    for fold in range(3):
        test_start = n // 2 + fold * test_size
        test_end = min(n, test_start + test_size)
        train_end = test_start - FUTURE_CANDLES
        if train_end < 150 or test_end <= test_start:
            continue
        train_labels = labels[:train_end]
        wait_threshold = tune_wait_threshold(rows[:train_end], train_labels, forward_returns[:train_end], round_trip_cost_pct)
        model = train_ensemble(rows[:train_end], train_labels)
        fold_actual, fold_predicted, fold_actionable, fold_regimes = [], [], [], []
        fold_raw_argmax_counts = {name: 0 for name in CLASSES}
        fold_probability_values = {name: [] for name in CLASSES}
        majority_label = max(range(len(CLASSES)), key=lambda k: train_labels.count(k))
        next_entry_index = test_start
        for row_index in range(test_start, test_end):
            row, actual = rows[row_index], labels[row_index]
            probs = predict_ensemble(model, row)
            raw_candidate = max(range(len(CLASSES)), key=lambda k: probs[k])
            fold_raw_argmax_counts[CLASSES[raw_candidate]] += 1
            for class_index, class_name in enumerate(CLASSES):
                fold_probability_values[class_name].append(float(probs[class_index]))
            decision_diagnostics["raw_argmax_counts"][CLASSES[raw_candidate]] += 1
            if raw_candidate in (0, 2):
                candidate_name = CLASSES[raw_candidate]
                ordered_probs = sorted((float(value) for value in probs), reverse=True)
                candidate_margin = ordered_probs[0] - ordered_probs[1]
                decision_diagnostics["directional_candidate_scores"][candidate_name].append(float(probs[raw_candidate]))
                decision_diagnostics["directional_candidate_margins"][candidate_name].append(candidate_margin)
            predicted = predict_actionable_class(probs, wait_threshold)
            decision_diagnostics["actionable_counts"][CLASSES[predicted]] += 1
            if predicted == 1 and raw_candidate in (0, 2):
                block_reason = actionable_block_reason(probs, wait_threshold)
                if block_reason == "no_qualifying_cost_aware_calibration":
                    decision_diagnostics["blocked_by_no_qualifying_calibration"] += 1
                elif block_reason == "wait_probability":
                    decision_diagnostics["blocked_by_wait_probability"] += 1
                elif block_reason == "direction_confidence":
                    decision_diagnostics["blocked_by_direction_confidence"] += 1
                elif block_reason == "confidence_margin":
                    decision_diagnostics["blocked_by_confidence_margin"] += 1
            fold_actual.append(actual)
            # Classifier quality must be measured on its raw argmax output.
            # Applying the WAIT/trade filter before classification metrics makes
            # an abstaining policy look like a WAIT-only classifier and hides
            # whether the underlying model distinguishes LONG/SHORT/WAIT.
            fold_predicted.append(raw_candidate)
            fold_actionable.append(predicted)
            fold_regimes.append(classify_feature_regime(row))
            # Non-overlapping 15m trades; each position is held for exactly 3 closed 5m candles.
            if forward_returns is not None and predicted in (0, 2) and row_index >= next_entry_index:
                side = 1.0 if predicted == 2 else -1.0
                gross_pct = float(forward_returns[row_index]) * side * 100.0
                net_pct = gross_pct - round_trip_cost_pct
                backtest_trades.append({
                    "fold": fold + 1, "row_index": row_index,
                    "side": CLASSES[predicted], "gross_return_pct": gross_pct,
                    "estimated_net_return_pct": net_pct
                })
                next_entry_index = row_index + FUTURE_CANDLES
        fold_metrics = classification_metrics(fold_actual, fold_predicted)
        fold_baseline = sum(1 for actual in fold_actual if actual == majority_label)
        baseline_correct += fold_baseline
        baseline_total += len(fold_actual)
        fold_regime_metrics = {}
        for regime in ("BULL_TREND", "BEAR_TREND", "RANGE_CHOP", "TRANSITION"):
            indices = [i for i, value in enumerate(fold_regimes) if value == regime]
            if indices:
                fold_regime_metrics[regime] = classification_metrics(
                    [fold_actual[i] for i in indices],
                    [fold_predicted[i] for i in indices]
                )
        fold_results.append({
            "fold": fold + 1, "train_samples": train_end,
            "test_samples": len(fold_actual),
            "wait_threshold": wait_threshold,
            "train_majority_class": CLASSES[majority_label],
            "majority_baseline_accuracy": round(fold_baseline / len(fold_actual) * 100, 2),
            "label_diagnostics": {
                "training": class_distribution(train_labels),
                "test": class_distribution(fold_actual),
                "raw_argmax_counts": fold_raw_argmax_counts,
                "mean_predicted_probability_pct": {
                    name: round(sum(values) / len(values) * 100.0, 3) if values else None
                    for name, values in fold_probability_values.items()
                },
                "p90_predicted_probability_pct": {
                    name: round(sorted(values)[min(len(values)-1, int(0.90 * (len(values)-1)))] * 100.0, 3)
                    if values else None
                    for name, values in fold_probability_values.items()
                }
            },
            "metrics": fold_metrics,
            "regime_metrics": fold_regime_metrics
        })
        actual_all.extend(fold_actual)
        predicted_all.extend(fold_predicted)
        actionable_all.extend(fold_actionable)
        regime_all.extend(fold_regimes)
    if not actual_all:
        raise ValueError("Walk-forward validation could not create a valid fold.")
    aggregate = classification_metrics(actual_all, predicted_all)
    aggregate["actionable_decision_metrics"] = classification_metrics(actual_all, actionable_all)
    aggregate["actionable_decision_metrics"]["note"] = "Metrics after WAIT/confidence/calibration filters; separate from raw classifier quality."
    aggregate["classification_metrics_source"] = "raw_argmax_before_actionability_filters"
    aggregate["out_of_sample_samples"] = len(actual_all)
    aggregate["majority_class_baseline_pct"] = round(
        baseline_correct / max(1, baseline_total) * 100, 2
    )
    aggregate["balanced_random_baseline_pct"] = round(100 / len(CLASSES), 2)
    aggregate["decision_diagnostics"] = {
        "raw_argmax_counts": decision_diagnostics["raw_argmax_counts"],
        "actionable_counts": decision_diagnostics["actionable_counts"],
        "blocked_by_no_qualifying_calibration": decision_diagnostics["blocked_by_no_qualifying_calibration"],
        "blocked_by_wait_probability": decision_diagnostics["blocked_by_wait_probability"],
        "blocked_by_direction_confidence": decision_diagnostics["blocked_by_direction_confidence"],
        "blocked_by_confidence_margin": decision_diagnostics["blocked_by_confidence_margin"],
        "directional_candidate_score_summary": {
            side: {
                "count": len(values),
                "mean_pct": round(sum(values) / len(values) * 100.0, 2) if values else None,
                "p90_pct": round(sorted(values)[min(len(values)-1, int(0.90 * (len(values)-1)))] * 100.0, 2) if values else None
            }
            for side, values in decision_diagnostics["directional_candidate_scores"].items()
        },
        "directional_candidate_margin_mean_pct": {
            side: round(sum(values) / len(values) * 100.0, 2) if values else None
            for side, values in decision_diagnostics["directional_candidate_margins"].items()
        },
        "note": "Diagnostics only. Does not change WAIT/LONG/SHORT decisions or validation thresholds."
    }
    aggregate["regime_breakdown"] = {}
    for regime in ("BULL_TREND", "BEAR_TREND", "RANGE_CHOP", "TRANSITION"):
        indices = [i for i, value in enumerate(regime_all) if value == regime]
        if indices:
            aggregate["regime_breakdown"][regime] = classification_metrics(
                [actual_all[i] for i in indices],
                [predicted_all[i] for i in indices]
            )
    if forward_returns is not None:
        net_values = [item["estimated_net_return_pct"] for item in backtest_trades]
        directional_performance = {}
        for side in ("SHORT", "LONG"):
            side_trades = [item for item in backtest_trades if item["side"] == side]
            side_returns = [item["estimated_net_return_pct"] for item in side_trades]
            directional_performance[side] = {
                "trades": len(side_trades),
                "net_win_rate_pct": round(sum(1 for value in side_returns if value > 0) / len(side_returns) * 100.0, 2) if side_returns else None,
                "average_net_trade_return_pct": round(sum(side_returns) / len(side_returns), 5) if side_returns else None
            }
        equity = 1.0
        peak = 1.0
        max_drawdown = 0.0
        for value in net_values:
            equity *= max(0.0, 1.0 + value / 100.0)
            peak = max(peak, equity)
            if peak > 0:
                max_drawdown = max(max_drawdown, (peak-equity)/peak*100.0)
        aggregate["cost_aware_backtest"] = {
            "status": "OUT-OF-SAMPLE — NON-OVERLAPPING 15M HOLDS",
            "trades": len(backtest_trades),
            "round_trip_cost_assumption_pct": round_trip_cost_pct,
            "cost_assumption": "0.05% taker fee + 0.02% slippage per side; funding excluded",
            "gross_win_rate_pct": round(
                sum(1 for item in backtest_trades if item["gross_return_pct"] > 0) /
                len(backtest_trades) * 100.0, 2
            ) if backtest_trades else None,
            "estimated_net_win_rate_pct": round(
                sum(1 for value in net_values if value > 0) /
                len(net_values) * 100.0, 2
            ) if net_values else None,
            "average_net_trade_return_pct": round(sum(net_values)/len(net_values), 5)
                if net_values else None,
            "compounded_net_return_pct": round((equity-1.0)*100.0, 4)
                if net_values else None,
            "net_max_drawdown_pct": round(max_drawdown, 4) if net_values else None,
            "directional_performance": directional_performance,
            "trade_sample": backtest_trades[-20:],
            "warning": "Illustrative costs only; real spread, funding, fills and exchange fees may differ."
        }
    return aggregate, fold_results


def candle_atr(candles, index, period=14):
    start=max(1,index-period+1); trs=[]
    for j in range(start,index+1):
        c,prev=candles[j],candles[j-1]["close"]
        trs.append(max(c["high"]-c["low"],abs(c["high"]-prev),abs(c["low"]-prev)))
    return sum(trs)/len(trs) if trs else 0.0

def multi_timeframe_trend_alignment(data):
    """Compare confirmed EMA structure across available timeframes."""
    details = {}
    directions = []
    for tf, candles in data.items():
        closes = [x["close"] for x in candles]
        if len(closes) < 200:
            details[tf] = {"trend": "INSUFFICIENT HISTORY", "samples": len(closes)}
            continue
        e20 = ema(closes, 20)
        e50 = ema(closes, 50)
        e200 = ema(closes, 200)
        last = closes[-1]
        slope = (e20[-1] / e20[-6] - 1.0) if e20[-6] else 0.0
        if last > e20[-1] > e50[-1] > e200[-1] and slope > 0:
            trend, direction = "BULLISH", 1
        elif last < e20[-1] < e50[-1] < e200[-1] and slope < 0:
            trend, direction = "BEARISH", -1
        else:
            trend, direction = "MIXED", 0
        directions.append(direction)
        details[tf] = {
            "trend": trend,
            "ema20_slope_pct": round(slope * 100, 4),
            "close_vs_ema200_pct": round((last / e200[-1] - 1.0) * 100, 4) if e200[-1] else 0.0,
            "samples": len(closes)
        }
    total = len(directions)
    bullish = sum(1 for x in directions if x == 1)
    bearish = sum(1 for x in directions if x == -1)
    mixed = total - bullish - bearish
    score = (bullish - bearish) / total if total else 0.0
    if total < 3:
        label = "INSUFFICIENT TIMEFRAMES"
    elif bullish >= total - 1:
        label = "STRONG BULLISH ALIGNMENT"
    elif bearish >= total - 1:
        label = "STRONG BEARISH ALIGNMENT"
    elif bullish > bearish:
        label = "PARTIAL BULLISH ALIGNMENT"
    elif bearish > bullish:
        label = "PARTIAL BEARISH ALIGNMENT"
    else:
        label = "MIXED / NO ALIGNMENT"
    return {
        "alignment": label,
        "alignment_score": round(score, 3),
        "bullish_timeframes": bullish,
        "bearish_timeframes": bearish,
        "mixed_timeframes": mixed,
        "timeframes_checked": total,
        "by_timeframe": details,
        "note": "EMA alignment is contextual confirmation, not a standalone entry signal."
    }


def advanced_regime(data):
    c=data["5m"]; closes=[x["close"] for x in c]
    e20=ema(closes,20); e50=ema(closes,50); e200=ema(closes,200)
    atr_now=candle_atr(c,len(c)-1,14)
    av=[candle_atr(c,i,14) for i in range(max(20,len(c)-120),len(c))]
    atr_base=sum(av)/len(av) if av else atr_now
    slope=e20[-1]/e50[-1]-1.0 if e50[-1] else 0.0
    bull=closes[-1]>e50[-1]>e200[-1]
    bear=closes[-1]<e50[-1]<e200[-1]
    ratio=atr_now/atr_base if atr_base else 1.0
    if ratio>1.45: regime="HIGH VOLATILITY"
    elif bull and slope>0.001: regime="BULL TREND"
    elif bear and slope< -0.001: regime="BEAR TREND"
    elif abs(slope)<0.0015: regime="RANGE / CHOP"
    else: regime="TRANSITION"
    prior=c[-21:-1]; hi=max(x["high"] for x in prior); lo=min(x["low"] for x in prior)
    sweep="NONE"; sweep_detail=None
    # Scan recent completed 5m candles instead of only the latest bar, so a
    # sweep is not immediately forgotten when a few candles pass.
    for offset in range(1, min(9, len(c)-20)):
        last=c[-offset]
        preceding=c[-offset-20:-offset]
        if len(preceding)<20: continue
        prior_hi=max(x["high"] for x in preceding)
        prior_lo=min(x["low"] for x in preceding)
        if last["high"]>prior_hi and last["close"]<prior_hi:
            sweep="BEARISH HIGH-SIDE LIQUIDITY SWEEP"
            sweep_detail={"direction":"BEARISH","level":round(prior_hi,2),
                          "wick_extreme":round(last["high"],2),"close":round(last["close"],2),
                          "candle_time":int(last.get("time",0)),"bars_ago":offset-1}
            break
        if last["low"]<prior_lo and last["close"]>prior_lo:
            sweep="BULLISH LOW-SIDE LIQUIDITY SWEEP"
            sweep_detail={"direction":"BULLISH","level":round(prior_lo,2),
                          "wick_extreme":round(last["low"],2),"close":round(last["close"],2),
                          "candle_time":int(last.get("time",0)),"bars_ago":offset-1}
            break
    return {"regime":regime,"atr_ratio":round(ratio,3),"trend_slope_pct":round(slope*100,4),
            "liquidity_sweep":sweep,"liquidity_sweep_detail":sweep_detail,
            "range_high":round(hi,2),"range_low":round(lo,2),
            "explanation":"Volatility expansion" if regime=="HIGH VOLATILITY" else
            "EMA structure and slope" if regime in ("BULL TREND","BEAR TREND") else
            "Low directional separation" if regime=="RANGE / CHOP" else "Trend transition"}


def advanced_breakout_squeeze(data):
    """
    Rule-based market-structure context. It is descriptive, not a standalone
    trade signal. Uses only closed candles and prior-window levels.
    """
    candles = data["5m"]
    if len(candles) < 100:
        return {"status": "INSUFFICIENT DATA", "signal": "WAIT"}

    closes = [float(x["close"]) for x in candles]
    highs = [float(x["high"]) for x in candles]
    lows = [float(x["low"]) for x in candles]
    volumes = [float(x.get("volume", 0.0)) for x in candles]
    last = candles[-1]
    atr_values = [candle_atr(candles, i, 14) for i in range(max(20, len(candles)-120), len(candles))]
    atr_now = max(1e-12, atr_values[-1] if atr_values else candle_atr(candles, len(candles)-1, 14))
    atr_base = sum(atr_values[:-1]) / max(1, len(atr_values)-1) if len(atr_values)>1 else atr_now
    atr_ratio = atr_now / max(atr_base, 1e-12)

    widths = []
    for end in range(max(19, len(closes)-120), len(closes)):
        window = closes[end-19:end+1]
        mean = sum(window)/20.0
        variance = sum((v-mean)**2 for v in window)/20.0
        sd = math.sqrt(variance)
        widths.append((4.0*sd)/max(mean, 1e-12))
    current_width = widths[-1] if widths else 0.0
    width_rank = (sum(1 for value in widths if value <= current_width)/len(widths)*100.0) if widths else 100.0

    prior20_high = max(highs[-21:-1]); prior20_low = min(lows[-21:-1])
    prior50_high = max(highs[-51:-1]); prior50_low = min(lows[-51:-1])
    prior_volume = volumes[-21:-1]
    volume_base = sum(prior_volume)/max(1,len(prior_volume))
    volume_ratio = volumes[-1]/max(volume_base,1e-12)
    candle_range = max(1e-12, highs[-1]-lows[-1])
    close_location = (closes[-1]-lows[-1])/candle_range

    compression = width_rank <= 20.0 and atr_ratio <= 0.90
    bullish_break = closes[-1] > prior20_high + 0.10*atr_now
    bearish_break = closes[-1] < prior20_low - 0.10*atr_now
    volume_confirm = volume_ratio >= 1.20
    bullish_confirmed = bullish_break and volume_confirm and close_location >= 0.70
    bearish_confirmed = bearish_break and volume_confirm and close_location <= 0.30

    if bullish_confirmed:
        breakout = "BULLISH_BREAKOUT_CONFIRMED"
        candidate = "LONG_BIAS"
    elif bearish_confirmed:
        breakout = "BEARISH_BREAKDOWN_CONFIRMED"
        candidate = "SHORT_BIAS"
    elif bullish_break:
        breakout = "BULLISH_BREAKOUT_UNCONFIRMED"
        candidate = "WAIT"
    elif bearish_break:
        breakout = "BEARISH_BREAKDOWN_UNCONFIRMED"
        candidate = "WAIT"
    else:
        breakout = "NO_CONFIRMED_BREAKOUT"
        candidate = "WAIT"

    squeeze_score = 0
    if width_rank <= 20: squeeze_score += 40
    elif width_rank <= 35: squeeze_score += 20
    if atr_ratio <= 0.80: squeeze_score += 30
    elif atr_ratio <= 0.95: squeeze_score += 15
    if volume_ratio < 0.85: squeeze_score += 15
    if abs(closes[-1]/max(closes[-5],1e-12)-1.0) < 0.002: squeeze_score += 15

    expansion = atr_ratio >= 1.25 and volume_ratio >= 1.20
    return {
        "status": "AVAILABLE",
        "volatility_compression": bool(compression),
        "squeeze_score_0_100": min(100, squeeze_score),
        "bollinger_width_pct": round(current_width*100,4),
        "bollinger_width_percentile_lookback": round(width_rank,2),
        "atr_expansion_ratio": round(atr_ratio,3),
        "volume_ratio_vs_prior_20": round(volume_ratio,3),
        "close_location_in_candle_pct": round(close_location*100,2),
        "prior_20_candle_high": round(prior20_high,2),
        "prior_20_candle_low": round(prior20_low,2),
        "prior_50_candle_high": round(prior50_high,2),
        "prior_50_candle_low": round(prior50_low,2),
        "breakout_state": breakout,
        "breakout_candidate_bias": candidate,
        "volatility_expansion": bool(expansion),
        "confirmation": {
            "price_close_beyond_prior_20_level": bool(bullish_break or bearish_break),
            "volume_at_least_1_2x": bool(volume_confirm),
            "candle_close_location_confirmed": bool(
                (bullish_break and close_location >= 0.70) or
                (bearish_break and close_location <= 0.30)
            )
        },
        "warning": "Context only, not an order or guaranteed prediction. Unconfirmed breaks remain WAIT."
    }


def advanced_horizon_models(data, prepared):
    base=data["5m"]; output={}
    for horizon,label in ((3,"15m"),(6,"30m"),(12,"60m"),(48,"4h")):
        rows,labels=[],[]; start=max(200,len(base)-1400)
        for i in range(start,len(base)-horizon):
            x=combined_features(data,i,prepared)
            if x is None: continue
            move=base[i+horizon]["close"]/base[i]["close"]-1.0
            vol=candle_atr(base,i,14)/base[i]["close"]
            threshold=max(0.00035,vol*0.20*math.sqrt(horizon/3.0))
            labels.append(2 if move>threshold else 0 if move< -threshold else 1); rows.append(x)
        if len(rows)<300:
            output[label]={"signal":"WAIT","status":"INSUFFICIENT DATA","samples":len(rows)}; continue
        split=int(len(rows)*0.80); purge=max(3,horizon)
        train_rows,train_labels=rows[:max(0,split-purge)],labels[:max(0,split-purge)]
        test_rows,test_labels=rows[split:],labels[split:]
        if len(train_rows)<200 or len(test_rows)<30:
            output[label]={"signal":"WAIT","status":"INSUFFICIENT VALIDATION","samples":len(rows)}; continue
        model=train_model(train_rows,train_labels,epochs=30,learning_rate=0.02,l2=0.015)
        probs_test=[predict(model,x) for x in test_rows]
        pred=[max(range(3),key=lambda k:p[k]) for p in probs_test]
        metrics=classification_metrics(test_labels,pred)
        latest=combined_features(data,len(base)-1,prepared); probs=predict(model,latest)
        ranked=sorted(probs,reverse=True); margin=ranked[0]-ranked[1]
        candidate=CLASSES[max(range(3),key=lambda k:probs[k])]
        signal=candidate if candidate!="WAIT" and metrics["accuracy"]>=38.0 and metrics["macro_f1"]>=25.0 and margin>=0.10 else "WAIT"
        output[label]={"signal":signal,"raw_model_class":candidate,
            "scores":{name:round(probs[k]*100,2) for k,name in enumerate(CLASSES)},
            "confidence_margin":round(margin*100,2),"holdout_accuracy":metrics["accuracy"],
            "macro_f1":metrics["macro_f1"],"training_samples":len(train_rows),
            "validation_samples":len(test_rows),
            "status":"VALIDATED HOLDOUT" if signal!="WAIT" else "WEAK EDGE — WAIT"}
    return output






def build_lstm_tradeflow_dataset(data, prepared, days=3):
    """
    Build a full-length LSTM dataset with timestamp-aligned historical
    aggTrade flow where available, and exchange-kline taker-buy volume for
    recent/current candles. An explicit availability flag marks missing flow.
    """
    result = {
        "status": "UNAVAILABLE", "provider": "Binance Vision USD-M aggTrades + Binance kline taker-buy volume",
        "days_requested": days, "days_loaded": 0, "trade_records": 0,
        "covered_samples": 0,
        "features": ["taker_delta_pct", "taker_buy_ratio",
                     "log_trade_count", "taker_volume_to_candle_volume",
                     "tradeflow_available"],
        "limitations": [
            "AggTrade-derived delta is a BTCUSDT taker-flow proxy, not exchange-wide true CVD.",
            "Kline taker-buy volume is used when an aggTrade bucket is unavailable.",
            "Missing flow is explicitly marked unavailable; no future observations are joined.",
            "Historical OI, funding and order-book depth are not included in this dataset."
        ]
    }
    try:
        flow_by_bucket = {}
        now = datetime.now(timezone.utc)
        loaded_sources = set()
        for offset in range(1, max(1, min(int(days), 5)) + 1):
            day = (now.date() - timedelta(days=offset)).isoformat()
            url = (
                "https://data.binance.vision/data/futures/um/daily/aggTrades/"
                f"BTCUSDT/BTCUSDT-aggTrades-{day}.zip"
            )
            request = urllib.request.Request(
                url, headers={"User-Agent": "BTC-Signal-Pro-Elite/5.5"}
            )
            try:
                with urllib.request.urlopen(request, timeout=60) as response:
                    archive = zipfile.ZipFile(io.BytesIO(response.read()))
                if not archive.namelist():
                    continue
                day_records = 0
                with archive.open(archive.namelist()[0]) as csv_file:
                    reader = csv.reader(io.TextIOWrapper(csv_file, encoding="utf-8"))
                    for row in reader:
                        if len(row) < 7 or not row[0].isdigit():
                            continue
                        stamp = int(row[5])
                        bucket = (stamp // 300_000) * 300_000
                        quantity = float(row[2])
                        if quantity <= 0:
                            continue
                        stats = flow_by_bucket.setdefault(bucket, [0.0, 0.0, 0])
                        # isBuyerMaker=True means the aggressive taker was selling.
                        if row[6].strip().lower() == "true":
                            stats[1] += quantity
                        else:
                            stats[0] += quantity
                        stats[2] += 1
                        day_records += 1
                if day_records:
                    result["days_loaded"] += 1
                    result["trade_records"] += day_records
                    loaded_sources.add("AGGTRADES")
                print(f"Loaded {day_records} Binance Futures aggTrades for {day}")
            except Exception as exc:
                print(f"Binance Vision aggTrades unavailable for {day}: {exc}")

        candles = data["5m"]
        rows, labels = [], []
        aggtrade_samples = 0
        kline_samples = 0
        for index in range(200, len(candles) - FUTURE_CANDLES):
            candle = candles[index]
            bucket = (int(candle["time"]) // 300_000) * 300_000
            stats = flow_by_bucket.get(bucket)
            total = 0.0
            trade_count = 0
            available = 0.0
            if stats and stats[0] + stats[1] > 0:
                buy_volume, sell_volume, trade_count = stats
                total = buy_volume + sell_volume
                available = 1.0
                aggtrade_samples += 1
            else:
                volume = float(candle.get("volume", 0.0))
                taker_buy = candle.get("taker_buy_volume")
                if taker_buy is not None and volume > 0:
                    buy_volume = max(0.0, min(float(taker_buy), volume))
                    sell_volume = max(0.0, volume - buy_volume)
                    total = buy_volume + sell_volume
                    available = 1.0
                    kline_samples += 1
                else:
                    buy_volume = sell_volume = 0.0

            if available:
                delta = (buy_volume - sell_volume) / max(total, 1e-12)
                buy_ratio = buy_volume / max(total, 1e-12)
                log_count = math.log1p(trade_count)
                volume_ratio = total / max(float(candle.get("volume", 0.0)), 1e-12)
            else:
                delta, buy_ratio, log_count, volume_ratio = 0.0, 0.5, 0.0, 0.0

            base = combined_features(data, index, prepared)
            if base is None:
                continue
            rows.append(base + [delta, buy_ratio, log_count, volume_ratio, available])
            move = candles[index + FUTURE_CANDLES]["close"] / candle["close"] - 1.0
            threshold = adaptive_move_threshold(candles, index, FUTURE_CANDLES)
            labels.append(2 if move > threshold else 0 if move < -threshold else 1)

        eligible = max(1, len(candles) - 203)
        result["covered_samples"] = aggtrade_samples + kline_samples
        result["aggtrade_samples"] = aggtrade_samples
        result["kline_taker_samples"] = kline_samples
        result["coverage_pct_of_eligible_candles"] = round(
            result["covered_samples"] / eligible * 100.0, 2
        )
        result["samples"] = len(rows)
        if len(rows) < 250:
            result["status"] = "INSUFFICIENT MARKET HISTORY"
            return [], [], result
        if aggtrade_samples:
            result["status"] = "READY" if result["coverage_pct_of_eligible_candles"] >= 90 else "PARTIAL"
            result["note"] = "Full chronological dataset retained; aggTrade features override kline taker-buy proxy where available."
        elif kline_samples:
            result["status"] = "KLINE TAKER-FLOW FALLBACK"
            result["note"] = "Historical aggTrade archive unavailable; Binance kline taker-buy volume is used where present."
        else:
            result["status"] = "MARKET ONLY — FLOW UNAVAILABLE"
            result["note"] = "Flow fields are explicitly flagged unavailable; no synthetic flow values are treated as observed."
        result["sources_used"] = sorted(loaded_sources | ({"KLINE_TAKER_BUY"} if kline_samples else set()))
        return rows, labels, result
    except Exception as exc:
        result["status"] = "FETCH ERROR"
        result["error"] = str(exc)[:240]
        return [], [], result

def build_lstm_derivatives_dataset(data, prepared, oi_pages=12):
    """
    Build a recent, timestamp-aligned LSTM-only dataset enriched with public
    Bybit historical OI and funding. Every feature is backward-as-of joined;
    no future derivatives observation is used for an earlier candle.
    """
    result = {
        "status": "UNAVAILABLE", "provider": "Bybit public linear",
        "oi_points": 0, "funding_points": 0, "samples": 0,
        "features": ["oi_change_1h_pct", "oi_change_4h_pct",
                     "funding_rate", "oi_available", "funding_available"],
        "limitations": [
            "Historical derivatives features are currently OI and funding only.",
            "Taker-flow/CVD history and historical order-book snapshots are not yet integrated.",
            "Coverage is limited to the fetched public OI history window."
        ]
    }
    try:
        def bybit_get(path, params):
            query = urllib.parse.urlencode(params)
            request = urllib.request.Request(
                "https://api.bybit.com" + path + "?" + query,
                headers={"User-Agent": "BTC-Signal-Pro-Elite/5.3"}
            )
            with urllib.request.urlopen(request, timeout=15) as response:
                payload = json.loads(response.read().decode("utf-8"))
            if payload.get("retCode") != 0:
                raise ValueError(str(payload.get("retMsg", "Bybit API error")))
            return payload.get("result", {})

        oi_by_time = {}
        end_time = int(datetime.now(timezone.utc).timestamp() * 1000)
        for _ in range(max(1, min(oi_pages, 20))):
            payload = bybit_get("/v5/market/open-interest", {
                "category": "linear", "symbol": "BTCUSDT",
                "intervalTime": "5min", "limit": 200, "endTime": end_time
            })
            items = payload.get("list", [])
            if not items:
                break
            oldest = None
            for item in items:
                stamp = int(item["timestamp"])
                oi_by_time[stamp] = float(item["openInterest"])
                oldest = stamp if oldest is None else min(oldest, stamp)
            if oldest is None or oldest <= 0 or oldest >= end_time:
                break
            end_time = oldest - 1
            time.sleep(0.08)

        funding_by_time = {}
        payload = bybit_get("/v5/market/funding/history", {
            "category": "linear", "symbol": "BTCUSDT", "limit": 200
        })
        for item in payload.get("list", []):
            stamp = int(item["fundingRateTimestamp"])
            funding_by_time[stamp] = float(item["fundingRate"])

        oi_times = sorted(oi_by_time)
        funding_times = sorted(funding_by_time)
        result["oi_points"] = len(oi_times)
        result["funding_points"] = len(funding_times)
        if len(oi_times) < 120:
            result["status"] = "INSUFFICIENT HISTORICAL OI"
            return [], [], result

        candles = data["5m"]
        base_rows, base_labels = [], []
        oi_1h_index = 12
        oi_4h_index = 48
        for i in range(200, len(candles) - FUTURE_CANDLES):
            stamp = int(candles[i]["time"])
            oi_idx = bisect.bisect_right(oi_times, stamp) - 1
            if oi_idx < oi_4h_index:
                continue
            oi_stamp = oi_times[oi_idx]
            # Reject stale derivatives data rather than silently forward filling.
            if stamp - oi_stamp > 10 * 60 * 1000:
                continue
            old_1h = oi_by_time[oi_times[oi_idx - oi_1h_index]]
            old_4h = oi_by_time[oi_times[oi_idx - oi_4h_index]]
            current_oi = oi_by_time[oi_stamp]
            if old_1h <= 0 or old_4h <= 0:
                continue
            oi_change_1h = (current_oi / old_1h - 1.0) * 100.0
            oi_change_4h = (current_oi / old_4h - 1.0) * 100.0
            funding_idx = bisect.bisect_right(funding_times, stamp) - 1
            funding_available = funding_idx >= 0
            funding_rate = funding_by_time[funding_times[funding_idx]] if funding_available else 0.0
            base = combined_features(data, i, prepared)
            if base is None:
                continue
            move = candles[i + FUTURE_CANDLES]["close"] / candles[i]["close"] - 1.0
            threshold = adaptive_move_threshold(candles, i, FUTURE_CANDLES)
            label = 2 if move > threshold else 0 if move < -threshold else 1
            derivatives = [
                max(-25.0, min(25.0, oi_change_1h)),
                max(-40.0, min(40.0, oi_change_4h)),
                max(-0.01, min(0.01, funding_rate)),
                1.0,
                1.0 if funding_available else 0.0
            ]
            base_rows.append(base + derivatives)
            base_labels.append(label)

        result["samples"] = len(base_rows)
        result["coverage_start"] = datetime.fromtimestamp(oi_times[0]/1000, timezone.utc).isoformat()
        result["coverage_end"] = datetime.fromtimestamp(oi_times[-1]/1000, timezone.utc).isoformat()
        result["status"] = "AVAILABLE" if len(base_rows) >= 500 else "LIMITED COVERAGE"
        return base_rows, base_labels, result
    except Exception as exc:
        result["status"] = "FETCH ERROR"
        result["error"] = str(exc)[:220]
        return [], [], result



def load_matured_lstm_feedback(path="prediction_feedback.json", feature_mode=None,
                              sequence_length=24, feature_count=None, before_time_ms=None,
                              max_samples=500):
    """
    Return only matured, out-of-sample LSTM forecast windows from prior runs.
    Examples must match the current feature schema and predate the current
    chronological holdout. They are added to the training fold only.
    """
    try:
        with open(path, "r", encoding="utf-8") as handle:
            ledger = json.load(handle)
        records = ledger.get("predictions", []) if isinstance(ledger, dict) else []
    except (OSError, ValueError, TypeError):
        records = []
    examples = []
    for item in records:
        if item.get("model") != "lstm_sequence_15m" or item.get("status") != "EVALUATED":
            continue
        if item.get("actual_class") not in CLASSES:
            continue
        if feature_mode and item.get("feature_mode") != feature_mode:
            continue
        if before_time_ms is not None and int(item.get("prediction_time", 0)) >= int(before_time_ms):
            continue
        sequence = item.get("training_sequence")
        if not isinstance(sequence, list) or len(sequence) != sequence_length:
            continue
        if not all(isinstance(row, list) and len(row) == feature_count for row in sequence):
            continue
        try:
            values = [[float(value) for value in row] for row in sequence]
        except (TypeError, ValueError):
            continue
        examples.append((int(item.get("prediction_time", 0)), values,
                         CLASSES.index(item["actual_class"])))
    examples.sort(key=lambda item: item[0])
    examples = examples[-max_samples:]
    return [(sequence, label) for _, sequence, label in examples], {
        "status": "MATURED FEEDBACK READY" if examples else "COLLECTING COMPATIBLE OUTCOMES",
        "samples_added_to_training_fold": len(examples),
        "feature_mode": feature_mode,
        "chronological_cutoff_enforced": before_time_ms is not None,
        "validation_and_test_sets_untouched": True,
        "note": "Only previously matured, matching-schema 15m LSTM forecast windows are used; they are added to the fit fold, never validation or test."
    }


def lstm_sequence_forecast(rows, labels, sequence_length=24, feedback_examples=None):
    """
    True recurrent sequence model: PyTorch LSTM reads ordered 5m feature vectors.
    Uses a chronological purged holdout and training-only feature normalization.
    """
    try:
        import numpy as np
        import torch
        from torch import nn
        from torch.utils.data import DataLoader, TensorDataset, WeightedRandomSampler
    except Exception as exc:
        return {"signal": "WAIT", "status": "LSTM DEPENDENCY ERROR", "detail": str(exc)[:220]}

    if len(rows) != len(labels) or len(rows) < sequence_length + 420:
        return {"signal": "WAIT", "status": "INSUFFICIENT LSTM HISTORY",
                "samples": len(rows), "sequence_length": sequence_length}

    sequences, targets = [], []
    for end in range(sequence_length - 1, len(rows)):
        window = rows[end - sequence_length + 1:end + 1]
        sequences.append(window)
        targets.append(int(labels[end]))

    split = int(len(sequences) * 0.80)
    purge = sequence_length + FUTURE_CANDLES
    train_end = split - purge
    if train_end < 280 or len(sequences) - split < 60:
        return {"signal": "WAIT", "status": "INSUFFICIENT PURGED LSTM HOLDOUT",
                "training_samples": train_end, "validation_samples": len(sequences) - split}

    x_train = np.asarray(sequences[:train_end], dtype=np.float32)
    y_train = np.asarray(targets[:train_end], dtype=np.int64)
    x_test = np.asarray(sequences[split:], dtype=np.float32)
    y_test = np.asarray(targets[split:], dtype=np.int64)
    if len(set(y_train.tolist())) < 2:
        return {"signal": "WAIT", "status": "LSTM TRAINING HAS TOO FEW CLASSES"}

    # Normalize each feature using training-window observations only.
    feature_mean = x_train.reshape(-1, x_train.shape[-1]).mean(axis=0)
    feature_std = x_train.reshape(-1, x_train.shape[-1]).std(axis=0)
    feature_std[feature_std < 1e-8] = 1.0
    x_train = (x_train - feature_mean) / feature_std
    x_test = (x_test - feature_mean) / feature_std
    latest = np.asarray([rows[-sequence_length:]], dtype=np.float32)
    latest = (latest - feature_mean) / feature_std

    class LSTMClassifier(nn.Module):
        def __init__(self, input_size):
            super().__init__()
            self.lstm = nn.LSTM(
                input_size=input_size, hidden_size=48, num_layers=2,
                batch_first=True, dropout=0.15
            )
            self.norm = nn.LayerNorm(48)
            self.head = nn.Sequential(
                nn.Linear(48, 24), nn.ReLU(), nn.Dropout(0.15),
                nn.Linear(24, 3)
            )

        def forward(self, x):
            sequence_output, _ = self.lstm(x)
            last_state = self.norm(sequence_output[:, -1, :])
            return self.head(last_state)

    try:
        torch.set_num_threads(1)
        torch.manual_seed(42)
        np.random.seed(42)
        # Keep the last part of the training window for early stopping.
        inner_split = int(len(x_train) * 0.85)
        inner_purge = sequence_length + FUTURE_CANDLES
        fit_end = inner_split - inner_purge
        if fit_end < 200 or len(x_train) - inner_split < 25:
            return {"signal": "WAIT", "status": "INSUFFICIENT LSTM EARLY-STOP VALIDATION"}
        x_fit, y_fit = x_train[:fit_end], y_train[:fit_end]
        x_val, y_val = x_train[inner_split:], y_train[inner_split:]
        # Matured prior forecasts enrich the fit fold only. The chronological
        # validation and final holdout remain untouched to avoid leakage.
        feedback_added = 0
        if feedback_examples:
            compatible = [
                (sequence, label) for sequence, label in feedback_examples
                if len(sequence) == sequence_length
                and all(len(row) == x_train.shape[-1] for row in sequence)
                and int(label) in (0, 1, 2)
            ]
            if compatible:
                feedback_x = np.asarray([item[0] for item in compatible], dtype=np.float32)
                feedback_y = np.asarray([item[1] for item in compatible], dtype=np.int64)
                feedback_x = (feedback_x - feature_mean) / feature_std
                x_fit = np.concatenate((x_fit, feedback_x), axis=0)
                y_fit = np.concatenate((y_fit, feedback_y), axis=0)
                feedback_added = len(compatible)
        model = LSTMClassifier(x_train.shape[-1])
        counts = np.bincount(y_fit, minlength=3).astype(np.float32)
        # Mild inverse-square-root balancing prevents a dominant class from
        # monopolising predictions without letting rare classes overwhelm training.
        class_weights = np.sqrt(len(y_fit) / np.maximum(counts * 3.0, 1.0))
        class_weights = np.clip(class_weights, 0.70, 2.25)
        class_weights = class_weights / np.mean(class_weights)
        sample_weights = np.asarray([
            1.0 / math.sqrt(max(1.0, counts[int(label)])) for label in y_fit
        ], dtype=np.float64)
        sampler = WeightedRandomSampler(
            torch.as_tensor(sample_weights, dtype=torch.double),
            num_samples=len(sample_weights), replacement=True
        )
        loss_fn = nn.CrossEntropyLoss(weight=torch.tensor(class_weights, dtype=torch.float32))
        optimizer = torch.optim.AdamW(model.parameters(), lr=0.0007, weight_decay=0.025)
        train_ds = TensorDataset(torch.tensor(x_fit), torch.tensor(y_fit))
        loader = DataLoader(train_ds, batch_size=64, sampler=sampler)
        val_x = torch.tensor(x_val)
        val_y = torch.tensor(y_val)
        best_loss, best_state, best_epoch, patience = float("inf"), None, 0, 0
        for epoch in range(35):
            model.train()
            for batch_x, batch_y in loader:
                optimizer.zero_grad()
                loss = loss_fn(model(batch_x), batch_y)
                loss.backward()
                torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
                optimizer.step()
            model.eval()
            with torch.no_grad():
                val_loss = float(loss_fn(model(val_x), val_y).item())
            if val_loss < best_loss - 1e-4:
                best_loss = val_loss
                best_state = {key: value.detach().clone() for key, value in model.state_dict().items()}
                best_epoch = epoch + 1
                patience = 0
            else:
                patience += 1
            if patience >= 6:
                break
        if best_state is None:
            return {"signal": "WAIT", "status": "LSTM TRAINING DID NOT CONVERGE"}
        model.load_state_dict(best_state)
        model.eval()
        with torch.no_grad():
            test_probs = torch.softmax(model(torch.tensor(x_test)), dim=1).cpu().numpy()
            latest_probs = torch.softmax(model(torch.tensor(latest)), dim=1)[0].cpu().numpy()
        predicted = [int(value) for value in np.argmax(test_probs, axis=1)]
        metrics = classification_metrics(y_test.tolist(), predicted)
        predicted_distribution = {
            name: round(float(np.mean(np.asarray(predicted) == k)) * 100.0, 2)
            for k, name in enumerate(CLASSES)
        }
        actual_distribution = {
            name: round(float(np.mean(y_test == k)) * 100.0, 2)
            for k, name in enumerate(CLASSES)
        }
        majority = max(float(np.mean(y_test == k)) * 100.0 for k in range(3))
        ordered = sorted(float(value) for value in latest_probs)
        margin = ordered[-1] - ordered[-2]
        candidate = CLASSES[int(np.argmax(latest_probs))]
        directional_coverage = {
            name: float(np.mean(np.asarray(predicted) == k))
            for k, name in enumerate(CLASSES) if name in ("LONG", "SHORT")
        }
        directional_recall = {
            name: float(metrics["per_class"].get(name, {}).get("recall", 0.0))
            for name in ("LONG", "SHORT")
        }
        # A model that ignores either direction is not a usable directional forecaster.
        both_directions_tested = all(
            directional_coverage.get(name, 0.0) >= 0.05
            and directional_recall.get(name, 0.0) >= 10.0
            for name in ("LONG", "SHORT")
        )
        passed = (
            metrics["accuracy"] >= 40.0
            and metrics["accuracy"] >= majority + 2.0
            and metrics["macro_f1"] >= 30.0
            and both_directions_tested
            and margin >= 0.12
            and float(max(latest_probs)) >= 0.50
            and candidate != "WAIT"
        )
        return {
            "signal": candidate if passed else "WAIT",
            "raw_model_class": candidate,
            "scores": {name: round(float(latest_probs[k]) * 100.0, 2)
                       for k, name in enumerate(CLASSES)},
            "confidence_margin": round(margin * 100.0, 2),
            "holdout_accuracy": metrics["accuracy"],
            "macro_f1": metrics["macro_f1"],
            "majority_baseline_pct": round(majority, 2),
            "per_class_metrics": metrics["per_class"],
            "confusion_matrix": metrics["confusion_matrix"],
            "predicted_class_distribution_pct": predicted_distribution,
            "actual_holdout_class_distribution_pct": actual_distribution,
            "directional_coverage_pct": {name: round(value*100.0, 2) for name, value in directional_coverage.items()},
            "directional_recall_pct": {name: round(value, 2) for name, value in directional_recall.items()},
            "both_directions_tested": both_directions_tested,
            "class_balancing": "sqrt inverse-frequency weighted sampling + capped class-weighted loss",
            "training_samples": len(x_fit),
            "early_stop_validation_samples": len(x_val),
            "validation_samples": len(x_test),
            "sequence_length": sequence_length,
            "architecture": "2-layer PyTorch LSTM (48 hidden) + LayerNorm + dense classifier; balanced sequence sampling",
            "best_epoch": best_epoch,
            "matured_feedback_samples_used": feedback_added,
            "status": "VALIDATED LSTM MODEL" if passed else "WEAK EDGE — WAIT",
            "normalization": "training-only per-feature mean/std"
        }
    except Exception as exc:
        return {"signal": "WAIT", "status": "LSTM TRAINING ERROR", "detail": str(exc)[:260]}

def temporal_sequence_forecast(rows, labels, sequence_length=12):
    """Train a neural model on ordered windows of the previous 12 five-minute feature vectors."""
    try:
        import numpy as np
        from sklearn.pipeline import make_pipeline
        from sklearn.preprocessing import StandardScaler
        from sklearn.neural_network import MLPClassifier
    except Exception as exc:
        return {"signal": "WAIT", "status": "DEPENDENCY ERROR", "detail": str(exc)[:200]}
    if len(rows) != len(labels) or len(rows) < sequence_length + 350:
        return {"signal": "WAIT", "status": "INSUFFICIENT SEQUENCE HISTORY",
                "samples": len(rows), "sequence_length": sequence_length}
    sequences, sequence_labels = [], []
    for end in range(sequence_length - 1, len(rows)):
        window = rows[end - sequence_length + 1:end + 1]
        sequences.append([value for timestep in window for value in timestep])
        sequence_labels.append(labels[end])
    split = int(len(sequences) * 0.80)
    purge = sequence_length + FUTURE_CANDLES
    train_end = split - purge
    x_train = np.asarray(sequences[:train_end], dtype=float)
    y_train = np.asarray(sequence_labels[:train_end], dtype=int)
    x_test = np.asarray(sequences[split:], dtype=float)
    y_test = np.asarray(sequence_labels[split:], dtype=int)
    if len(x_train) < 250 or len(x_test) < 40 or len(set(y_train.tolist())) < 2:
        return {"signal": "WAIT", "status": "INSUFFICIENT PURGED HOLDOUT",
                "training_samples": len(x_train), "validation_samples": len(x_test)}
    network = make_pipeline(
        StandardScaler(),
        MLPClassifier(hidden_layer_sizes=(96, 48, 24), activation="relu",
                      solver="adam", alpha=0.02, batch_size=64,
                      learning_rate_init=0.0007, max_iter=100,
                      early_stopping=False, shuffle=False, random_state=42)
    )
    try:
        network.fit(x_train, y_train)
        raw = network.predict_proba(x_test)
        fitted_classes = list(network[-1].classes_)
        mapped = [[float(row[fitted_classes.index(k)]) if k in fitted_classes else 0.0
                   for k in range(len(CLASSES))] for row in raw]
        predictions = [max(range(3), key=lambda k: probs[k]) for probs in mapped]
        metrics = classification_metrics(y_test.tolist(), predictions)
        majority = max(sequence_labels[split:].count(k) / max(1, len(y_test)) * 100.0
                       for k in range(len(CLASSES)))
        latest_raw = network.predict_proba(np.asarray([sequences[-1]], dtype=float))[0]
        latest_probs = [float(latest_raw[fitted_classes.index(k)]) if k in fitted_classes else 0.0
                        for k in range(3)]
        total = sum(latest_probs) or 1.0
        latest_probs = [value / total for value in latest_probs]
        ranked = sorted(latest_probs, reverse=True)
        margin = ranked[0] - ranked[1]
        candidate = CLASSES[max(range(3), key=lambda k: latest_probs[k])]
        passed = (metrics["accuracy"] >= 38.0 and metrics["accuracy"] > majority
                  and metrics["macro_f1"] >= 30.0 and margin >= 0.10
                  and candidate != "WAIT")
        return {
            "signal": candidate if passed else "WAIT", "raw_model_class": candidate,
            "scores": {name: round(latest_probs[k] * 100, 2) for k, name in enumerate(CLASSES)},
            "confidence_margin": round(margin * 100, 2),
            "holdout_accuracy": metrics["accuracy"], "macro_f1": metrics["macro_f1"],
            "majority_baseline_pct": round(majority, 2),
            "training_samples": len(x_train), "validation_samples": len(x_test),
            "sequence_length": sequence_length,
            "input_order": "12 consecutive 5m feature vectors; oldest to newest",
            "architecture": "StandardScaler + MLP 96-48-24 (ReLU)",
            "status": "VALIDATED TEMPORAL MODEL" if passed else "WEAK EDGE — WAIT"
        }
    except Exception as exc:
        return {"signal": "WAIT", "status": "TRAINING ERROR", "detail": str(exc)[:240]}


def temporal_sequence_horizon_forecasts(data, prepared, sequence_length=12):
    """Independent ordered-sequence neural forecasts for 15m, 30m, 1h and 4h."""
    output = {}
    try:
        import numpy as np
        from sklearn.pipeline import make_pipeline
        from sklearn.preprocessing import StandardScaler
        from sklearn.neural_network import MLPClassifier
    except Exception as exc:
        return {"status": "DEPENDENCY ERROR", "detail": str(exc)[:200], "forecasts": {}}
    candles = data["5m"]
    for horizon, name in ((3, "15m"), (6, "30m"), (12, "1h"), (48, "4h")):
        indexed = []
        start = max(200, len(candles) - 1400)
        for i in range(start, len(candles) - horizon):
            features = combined_features(data, i, prepared)
            if features is None:
                continue
            move = candles[i + horizon]["close"] / candles[i]["close"] - 1.0
            volatility = candle_atr(candles, i, 14) / candles[i]["close"]
            threshold = max(0.00035, volatility * 0.20 * math.sqrt(horizon / FUTURE_CANDLES))
            label = 2 if move > threshold else 0 if move < -threshold else 1
            indexed.append((i, features, label))
        sequences, targets = [], []
        for end in range(sequence_length - 1, len(indexed)):
            window = indexed[end - sequence_length + 1:end + 1]
            # Skip gaps so each window represents consecutive five-minute candles.
            if any(window[k][0] + 1 != window[k + 1][0] for k in range(len(window) - 1)):
                continue
            sequences.append([value for _, row, _ in window for value in row])
            targets.append(window[-1][2])
        split = int(len(sequences) * 0.80)
        train_end = split - (sequence_length + horizon)
        x_train = np.asarray(sequences[:train_end], dtype=float)
        y_train = np.asarray(targets[:train_end], dtype=int)
        x_test = np.asarray(sequences[split:], dtype=float)
        y_test = np.asarray(targets[split:], dtype=int)
        if len(x_train) < 220 or len(x_test) < 35 or len(set(y_train.tolist())) < 2:
            output[name] = {"signal": "WAIT", "status": "INSUFFICIENT PURGED HOLDOUT",
                            "training_samples": len(x_train), "validation_samples": len(x_test)}
            continue
        model = make_pipeline(
            StandardScaler(),
            MLPClassifier(hidden_layer_sizes=(64, 32), activation="relu",
                          solver="adam", alpha=0.025, batch_size=64,
                          learning_rate_init=0.0006, max_iter=70,
                          early_stopping=False, shuffle=False, random_state=71 + horizon)
        )
        try:
            model.fit(x_train, y_train)
            raw_test = model.predict_proba(x_test)
            classes = list(model[-1].classes_)
            test_probs = [[float(row[classes.index(k)]) if k in classes else 0.0
                           for k in range(3)] for row in raw_test]
            predictions = [max(range(3), key=lambda k: row[k]) for row in test_probs]
            metrics = classification_metrics(y_test.tolist(), predictions)
            majority = max(targets[split:].count(k) / max(1, len(y_test)) * 100.0 for k in range(3))
            latest_window = []
            for candle_index in range(len(candles) - sequence_length, len(candles)):
                latest_row = combined_features(data, candle_index, prepared)
                if latest_row is None:
                    latest_window = []
                    break
                latest_window.append((candle_index, latest_row))
            if len(latest_window) != sequence_length or any(
                latest_window[k][0] + 1 != latest_window[k + 1][0]
                for k in range(sequence_length - 1)
            ):
                output[name] = {"signal": "WAIT", "status": "LATEST SEQUENCE UNAVAILABLE"}
                continue
            latest_vector = np.asarray([[
                value for _, row in latest_window for value in row
            ]], dtype=float)
            latest_raw = model.predict_proba(latest_vector)[0]
            probs = [float(latest_raw[classes.index(k)]) if k in classes else 0.0 for k in range(3)]
            total = sum(probs) or 1.0
            probs = [value / total for value in probs]
            ordered = sorted(probs, reverse=True)
            candidate = CLASSES[max(range(3), key=lambda k: probs[k])]
            margin = ordered[0] - ordered[1]
            passed = (metrics["accuracy"] >= 38.0 and metrics["accuracy"] > majority
                      and metrics["macro_f1"] >= 30.0 and margin >= 0.10
                      and candidate != "WAIT")
            output[name] = {
                "signal": candidate if passed else "WAIT",
                "raw_model_class": candidate,
                "scores": {label: round(probs[k] * 100.0, 2) for k, label in enumerate(CLASSES)},
                "confidence_margin": round(margin * 100.0, 2),
                "holdout_accuracy": metrics["accuracy"],
                "macro_f1": metrics["macro_f1"],
                "majority_baseline_pct": round(majority, 2),
                "training_samples": len(x_train),
                "validation_samples": len(x_test),
                "sequence_length": sequence_length,
                "purge_candles": sequence_length + horizon,
                "architecture": "StandardScaler + temporal MLP 64-32 (ReLU)",
                "status": "VALIDATED TEMPORAL MODEL" if passed else "WEAK EDGE — WAIT"
            }
        except Exception as exc:
            output[name] = {"signal": "WAIT", "status": "TRAINING ERROR", "detail": str(exc)[:200]}
    return {"status": "COMPLETE", "forecasts": output,
            "method": "four independent chronological sequence classifiers; 12 ordered 5m candles"}

def advanced_tree_ensemble(data, prepared):
    """Chronological Random Forest + gradient boosting + XGBoost ensemble."""
    try:
        import numpy as np
        from sklearn.ensemble import RandomForestClassifier, HistGradientBoostingClassifier
        from sklearn.pipeline import make_pipeline
        from sklearn.preprocessing import StandardScaler
        from sklearn.neural_network import MLPClassifier
    except Exception as exc:
        return {"status":"DEPENDENCY ERROR","detail":str(exc),"forecasts":{}}
    try:
        from xgboost import XGBClassifier
        xgb_available=True
    except Exception:
        XGBClassifier=None
        xgb_available=False
    base=data["5m"]; output={}
    for horizon,label in ((3,"15m"),(6,"30m"),(12,"60m"),(48,"4h")):
        rows,labels=[],[]; start=max(200,len(base)-1500)
        for i in range(start,len(base)-horizon):
            x=combined_features(data,i,prepared)
            if x is None: continue
            move=base[i+horizon]["close"]/base[i]["close"]-1.0
            vol=candle_atr(base,i,14)/base[i]["close"]
            threshold=max(0.00035,vol*0.20*math.sqrt(horizon/3.0))
            rows.append(x); labels.append(2 if move>threshold else 0 if move< -threshold else 1)
        if len(rows)<300:
            output[label]={"signal":"WAIT","status":"INSUFFICIENT DATA","samples":len(rows)}
            continue
        split=int(len(rows)*0.80); purge=max(3,horizon)
        x_train=np.asarray(rows[:split-purge],dtype=float)
        y_train=np.asarray(labels[:split-purge],dtype=int)
        x_test=np.asarray(rows[split:],dtype=float)
        y_test=np.asarray(labels[split:],dtype=int)
        if len(x_train)<200 or len(x_test)<30:
            output[label]={"signal":"WAIT","status":"INSUFFICIENT VALIDATION","samples":len(rows)}
            continue
        models={
            "random_forest":RandomForestClassifier(n_estimators=60,max_depth=8,min_samples_leaf=12,
                class_weight="balanced_subsample",n_jobs=2,random_state=42),
            "gradient_boosting":HistGradientBoostingClassifier(max_iter=100,learning_rate=0.06,
                max_leaf_nodes=15,l2_regularization=1.0,random_state=42),
            "neural_mlp":make_pipeline(StandardScaler(),MLPClassifier(hidden_layer_sizes=(48,24),
                activation="relu",solver="adam",alpha=0.01,batch_size=64,learning_rate_init=0.001,
                max_iter=60,early_stopping=True,validation_fraction=0.15,n_iter_no_change=8,
                random_state=42))
        }
        if xgb_available:
            models["xgboost"]=XGBClassifier(n_estimators=60,max_depth=3,learning_rate=0.04,
                subsample=0.85,colsample_bytree=0.85,min_child_weight=8,
                objective="multi:softprob",num_class=3,eval_metric="mlogloss",
                n_jobs=2,random_state=42,verbosity=0)
        all_probs=[]; model_metrics={}
        for name,estimator in models.items():
            try:
                estimator.fit(x_train,y_train)
                raw=estimator.predict_proba(x_test)
                classes=list(estimator.classes_)
                mapped=[[float(row[classes.index(k)]) if k in classes else 0.0 for k in range(3)] for row in raw]
                model_pred=[max(range(3),key=lambda k:p[k]) for p in mapped]
                metric=classification_metrics(y_test.tolist(),model_pred)
                latest_x=np.asarray([combined_features(data,len(base)-1,prepared)],dtype=float)
                latest_raw=estimator.predict_proba(latest_x)[0]
                latest_probs=[float(latest_raw[classes.index(k)]) if k in classes else 0.0 for k in range(3)]
                total=sum(latest_probs) or 1.0
                latest_probs=[p/total for p in latest_probs]
                all_probs.append(latest_probs)
                model_metrics[name]={"holdout_accuracy":metric["accuracy"],"macro_f1":metric["macro_f1"]}
            except Exception as exc:
                model_metrics[name]={"error":str(exc)[:180]}
        if not all_probs:
            output[label]={"signal":"WAIT","status":"ALL TREE MODELS FAILED","models":model_metrics}
            continue
        probs=[sum(p[k] for p in all_probs)/len(all_probs) for k in range(3)]
        ranked=sorted(probs,reverse=True); margin=ranked[0]-ranked[1]
        candidate=CLASSES[max(range(3),key=lambda k:probs[k])]
        avg_accuracy=sum(v["holdout_accuracy"] for v in model_metrics.values() if "holdout_accuracy" in v)/max(1,sum(1 for v in model_metrics.values() if "holdout_accuracy" in v))
        avg_f1=sum(v["macro_f1"] for v in model_metrics.values() if "macro_f1" in v)/max(1,sum(1 for v in model_metrics.values() if "macro_f1" in v))
        signal=candidate if candidate!="WAIT" and avg_accuracy>=38.0 and avg_f1>=25.0 and margin>=0.08 else "WAIT"
        output[label]={"signal":signal,"raw_model_class":candidate,
            "scores":{name:round(probs[k]*100,2) for k,name in enumerate(CLASSES)},
            "confidence_margin":round(margin*100,2),"holdout_accuracy":round(avg_accuracy,2),
            "macro_f1":round(avg_f1,2),"training_samples":len(x_train),"validation_samples":len(x_test),
            "models":model_metrics,"model_count":len(all_probs),
            "status":"VALIDATED TREE ENSEMBLE" if signal!="WAIT" else "WEAK EDGE — WAIT"}
    return {"status":"READY" if output else "NO FORECASTS",
            "algorithms":["Random Forest","Histogram Gradient Boosting","Neural MLP"]+(["XGBoost"] if xgb_available else []),
            "forecasts":output,
            "validation":"chronological holdout with horizon purge; scores are not calibrated win probabilities"}





def lstm_walk_forward_validate(rows, labels, sequence_length=24, folds=2):
    """
    Expanding-window chronological LSTM validation. Each fold fits its own
    scaler and model using only data before the purged test window.
    This is evaluation-only and never contributes to live signal approval.
    """
    try:
        import numpy as np
        import torch
        from torch import nn
        from torch.utils.data import DataLoader, TensorDataset, WeightedRandomSampler
    except Exception as exc:
        return {"status": "DEPENDENCY ERROR", "detail": str(exc)[:180]}

    if len(rows) != len(labels) or len(rows) < sequence_length + 400:
        return {"status": "INSUFFICIENT HISTORY", "samples": len(rows)}

    sequences = np.asarray([
        rows[end-sequence_length+1:end+1]
        for end in range(sequence_length-1, len(rows))
    ], dtype=np.float32)
    targets = np.asarray(labels[sequence_length-1:], dtype=np.int64)
    n = len(targets)
    test_size = max(40, n // 8)
    purge = sequence_length + FUTURE_CANDLES
    fold_metrics, actual_all, predicted_all = [], [], []

    class FoldLSTM(nn.Module):
        def __init__(self, input_size):
            super().__init__()
            self.lstm = nn.LSTM(input_size, 32, num_layers=1, batch_first=True)
            self.norm = nn.LayerNorm(32)
            self.head = nn.Sequential(nn.Linear(32, 16), nn.ReLU(), nn.Dropout(0.1), nn.Linear(16, 3))
        def forward(self, x):
            output, _ = self.lstm(x)
            return self.head(self.norm(output[:, -1, :]))

    try:
        torch.set_num_threads(1)
        for fold in range(folds):
            test_start = n - (folds-fold) * test_size
            test_end = min(n, test_start + test_size)
            train_end = test_start - purge
            if train_end < 260 or test_end - test_start < 30:
                continue

            x_train = sequences[:train_end].copy()
            y_train = targets[:train_end].copy()
            x_test = sequences[test_start:test_end].copy()
            y_test = targets[test_start:test_end].copy()
            if len(np.unique(y_train)) < 2:
                continue

            mean = x_train.reshape(-1, x_train.shape[-1]).mean(axis=0)
            std = x_train.reshape(-1, x_train.shape[-1]).std(axis=0)
            std[std < 1e-8] = 1.0
            x_train = (x_train-mean)/std
            x_test = (x_test-mean)/std

            inner = int(len(x_train)*0.85)
            fit_end = inner-purge
            if fit_end < 180 or len(x_train)-inner < 20:
                continue
            x_fit, y_fit = x_train[:fit_end], y_train[:fit_end]
            x_val, y_val = x_train[inner:], y_train[inner:]
            counts = np.bincount(y_fit, minlength=3).astype(np.float32)
            weights = np.asarray([1.0/math.sqrt(max(1.0, counts[int(v)])) for v in y_fit])
            sampler = WeightedRandomSampler(torch.as_tensor(weights,dtype=torch.double),len(weights),replacement=True)
            class_weights = np.sqrt(len(y_fit)/np.maximum(counts*3.0,1.0))
            class_weights = np.clip(class_weights,0.7,2.25)
            class_weights = class_weights/np.mean(class_weights)

            torch.manual_seed(100+fold)
            model = FoldLSTM(x_train.shape[-1])
            optimizer = torch.optim.AdamW(model.parameters(),lr=0.0007,weight_decay=0.025)
            loss_fn = nn.CrossEntropyLoss(weight=torch.tensor(class_weights,dtype=torch.float32))
            loader = DataLoader(TensorDataset(torch.tensor(x_fit),torch.tensor(y_fit)),batch_size=64,sampler=sampler)
            vx,vy=torch.tensor(x_val),torch.tensor(y_val)
            best_loss=float("inf"); best_state=None; patience=0
            for epoch in range(20):
                model.train()
                for bx,by in loader:
                    optimizer.zero_grad()
                    loss=loss_fn(model(bx),by); loss.backward()
                    torch.nn.utils.clip_grad_norm_(model.parameters(),1.0); optimizer.step()
                model.eval()
                with torch.no_grad(): val_loss=float(loss_fn(model(vx),vy).item())
                if val_loss < best_loss-1e-4:
                    best_loss=val_loss
                    best_state={k:v.detach().clone() for k,v in model.state_dict().items()}
                    patience=0
                else: patience+=1
                if patience>=4: break
            if best_state is None: continue
            model.load_state_dict(best_state); model.eval()
            with torch.no_grad():
                pred=torch.argmax(model(torch.tensor(x_test)),dim=1).cpu().numpy().tolist()
            actual=y_test.tolist()
            metrics=classification_metrics(actual,pred)
            majority=max(sum(1 for v in actual if v==k)/len(actual)*100 for k in range(3))
            fold_metrics.append({
                "fold":fold+1,"train_samples":int(train_end),"test_samples":len(actual),
                "accuracy":metrics["accuracy"],"macro_f1":metrics["macro_f1"],
                "majority_baseline_pct":round(majority,2),
                "per_class":metrics["per_class"]
            })
            actual_all.extend(actual); predicted_all.extend(pred)

        if not actual_all:
            return {"status":"INSUFFICIENT VALID WALK-FORWARD FOLDS","folds":[]}
        aggregate=classification_metrics(actual_all,predicted_all)
        aggregate["majority_baseline_pct"] = round(
            max(sum(1 for value in actual_all if value == class_id)
                for class_id in range(3)) / len(actual_all) * 100.0, 2
        )
        return {
            "status":"EVALUATION ONLY — NOT USED FOR SIGNAL APPROVAL",
            "fold_count":len(fold_metrics),"folds":fold_metrics,
            "aggregate_accuracy":aggregate["accuracy"],
            "aggregate_macro_f1":aggregate["macro_f1"],
            "aggregate_confusion_matrix":aggregate["confusion_matrix"],
            "aggregate_per_class":aggregate["per_class"],
            "test_samples":len(actual_all),
            "method":"expanding chronological windows; per-fold train-only scaling; purged sequence/label overlap; inner chronological early stopping"
        }
    except Exception as exc:
        return {"status":"WALK-FORWARD ERROR","detail":str(exc)[:220],"folds":fold_metrics}

def update_prediction_feedback(data, result, path="prediction_feedback.json"):
    """
    Resolve matured 15m forecasts against later closed candles and retain a
    bounded audit trail. This is evaluation feedback, not automatic retraining.
    """
    candles = data["5m"]
    candle_times = [item["time"] for item in candles]
    latest_time = candle_times[-1]
    try:
        with open(path, "r", encoding="utf-8") as handle:
            ledger = json.load(handle)
        if not isinstance(ledger, dict) or not isinstance(ledger.get("predictions"), list):
            ledger = {"version": 1, "predictions": []}
    except (OSError, ValueError, TypeError):
        ledger = {"version": 1, "predictions": []}

    records = ledger.get("predictions", [])
    for record in records:
        if record.get("status") != "PENDING":
            continue
        target_time = int(record.get("target_time", 0))
        target_index = bisect.bisect_left(candle_times, target_time)
        if target_index >= len(candles):
            continue
        # Do not score a forecast until the target candle itself is closed.
        actual_price = candles[target_index]["close"]
        start_price = float(record.get("reference_price", 0))
        if start_price <= 0:
            record["status"] = "INVALID"
            continue
        realized_return = actual_price / start_price - 1.0
        threshold = float(record.get("threshold_pct", MOVE_THRESHOLD))
        actual_class = 2 if realized_return > threshold else 0 if realized_return < -threshold else 1
        approved = record.get("approved_signal", "WAIT")
        directional_return = (
            realized_return if approved == "LONG" else
            -realized_return if approved == "SHORT" else None
        )
        record.update({
            "status": "EVALUATED",
            "actual_class": CLASSES[actual_class],
            "actual_return_pct": round(realized_return * 100.0, 5),
            "actual_close": actual_price,
            "evaluated_at_candle_time": candle_times[target_index],
            "correct": record.get("predicted_class") == CLASSES[actual_class],
            "approved_trade_return_gross_pct": round(directional_return * 100.0, 5)
                if directional_return is not None else None,
            "approved_trade_won": directional_return > 0 if directional_return is not None else None
        })

    prediction_time = latest_time
    origin_index = len(candles) - 1
    models = {}
    scores = result.get("class_scores", {})
    if scores:
        models["primary_ensemble"] = {
            "class": max(CLASSES, key=lambda name: float(scores.get(name, 0.0))),
            "scores": scores, "approved_signal": result.get("signal", "WAIT"),
            "horizon_candles": FUTURE_CANDLES
        }
    for component_name, component_scores in result.get("individual_model_scores", {}).items():
        if component_name in ("full_history_logistic", "recent_regime_logistic",
                              "nearest_centroid", "decision_stumps") and isinstance(component_scores, dict):
            models[component_name] = {
                "class": max(CLASSES, key=lambda name: float(component_scores.get(name, 0.0))),
                "scores": component_scores, "approved_signal": "WAIT",
                "horizon_candles": FUTURE_CANDLES
            }

    intelligence = result.get("advanced_intelligence", {})
    lstm = intelligence.get("lstm_sequence_model", {})
    if lstm.get("raw_model_class") in CLASSES:
        models["lstm_sequence_15m"] = {
            "class": lstm["raw_model_class"], "scores": lstm.get("scores", {}),
            "approved_signal": lstm.get("signal", "WAIT"), "horizon_candles": 3
        }
    temporal = intelligence.get("temporal_sequence_model", {})
    if temporal.get("raw_model_class") in CLASSES:
        models["temporal_sequence_15m"] = {
            "class": temporal["raw_model_class"], "scores": temporal.get("scores", {}),
            "approved_signal": temporal.get("signal", "WAIT"), "horizon_candles": 3
        }

    horizon_steps = {"15m": 3, "30m": 6, "60m": 12, "1h": 12, "4h": 48}
    for family, forecasts in (
        ("temporal_sequence", intelligence.get("temporal_sequence_horizons", {}).get("forecasts", {})),
        ("classic_horizon", intelligence.get("multi_horizon_forecasts", {})),
        ("tree_ensemble", intelligence.get("tree_ensemble", {}).get("forecasts", {}))
    ):
        for horizon_name, forecast in forecasts.items():
            if not isinstance(forecast, dict) or forecast.get("raw_model_class") not in CLASSES:
                continue
            horizon_candles = horizon_steps.get(horizon_name)
            if not horizon_candles:
                continue
            model_name = f"{family}_{horizon_name}"
            models[model_name] = {
                "class": forecast["raw_model_class"],
                "scores": forecast.get("scores", {}),
                "approved_signal": forecast.get("signal", "WAIT"),
                "horizon_candles": horizon_candles
            }

    known = {item.get("id") for item in records}
    for model_name, prediction in models.items():
        horizon_candles = int(prediction["horizon_candles"])
        target_time = prediction_time + horizon_candles * INTERVALS["5m"] * 60_000
        threshold_pct = adaptive_move_threshold(candles, origin_index, horizon_candles)
        record_id = f"{model_name}:{prediction_time}:{target_time}"
        if record_id in known:
            continue
        records.append({
            "id": record_id, "model": model_name,
            "prediction_time": prediction_time, "target_time": target_time,
            "horizon_minutes": horizon_candles * 5,
            "reference_price": candles[-1]["close"],
            "threshold_pct": threshold_pct,
            "predicted_class": prediction["class"],
            "approved_signal": prediction["approved_signal"],
            "scores": prediction["scores"], "status": "PENDING",
            "market_regime": result.get("advanced_intelligence", {}).get("market_regime", {}).get("regime"),
            **({
                "training_sequence": result.get("_feedback_training_sequence"),
                "feature_mode": result.get("_feedback_feature_mode")
            } if model_name == "lstm_sequence_15m" and result.get("_feedback_training_sequence") else {})
        })

    records = sorted(records, key=lambda item: int(item.get("prediction_time", 0)))[-1000:]
    summary = {}
    model_names = sorted({item.get("model", "unknown") for item in records})
    for model_name in model_names:
        evaluated = [item for item in records
                     if item.get("model") == model_name and item.get("status") == "EVALUATED"]
        pending = sum(1 for item in records
                      if item.get("model") == model_name and item.get("status") == "PENDING")
        if evaluated:
            accuracy = sum(1 for item in evaluated if item.get("correct")) / len(evaluated) * 100.0
            class_f1 = []
            for class_name in CLASSES:
                tp = sum(1 for item in evaluated
                         if item.get("predicted_class") == class_name
                         and item.get("actual_class") == class_name)
                fp = sum(1 for item in evaluated
                         if item.get("predicted_class") == class_name
                         and item.get("actual_class") != class_name)
                fn_count = sum(1 for item in evaluated
                               if item.get("predicted_class") != class_name
                               and item.get("actual_class") == class_name)
                precision = tp / (tp + fp) if tp + fp else 0.0
                recall = tp / (tp + fn_count) if tp + fn_count else 0.0
                class_f1.append(2 * precision * recall / (precision + recall)
                                if precision + recall else 0.0)
            macro_f1 = sum(class_f1) / len(CLASSES) * 100.0
        else:
            accuracy, macro_f1 = None, None
        directional_records = [
            item for item in evaluated
            if item.get("approved_signal") in ("LONG", "SHORT")
            and item.get("approved_trade_return_gross_pct") is not None
        ]
        directional_records.sort(key=lambda item: int(item.get("prediction_time", 0)))
        trade_returns = [float(item["approved_trade_return_gross_pct"]) for item in directional_records]
        equity = 1.0
        peak = 1.0
        max_drawdown = 0.0
        for trade_return in trade_returns:
            equity *= max(0.0, 1.0 + trade_return / 100.0)
            peak = max(peak, equity)
            if peak > 0:
                max_drawdown = max(max_drawdown, (peak-equity)/peak*100.0)
        # Illustrative round-trip execution assumptions: 0.05% taker fee per side
        # and 0.02% slippage per side. Funding is excluded unless separately observed.
        estimated_round_trip_cost_pct = 0.14
        net_returns = [value-estimated_round_trip_cost_pct for value in trade_returns]
        net_equity = 1.0
        net_peak = 1.0
        net_max_drawdown = 0.0
        for net_return in net_returns:
            net_equity *= max(0.0, 1.0 + net_return/100.0)
            net_peak = max(net_peak, net_equity)
            if net_peak > 0:
                net_max_drawdown = max(net_max_drawdown, (net_peak-net_equity)/net_peak*100.0)
        summary[model_name] = {
            "evaluated_predictions": len(evaluated),
            "pending_predictions": pending,
            "realized_accuracy_pct": round(accuracy, 2) if accuracy is not None else None,
            "realized_macro_f1_pct": round(macro_f1, 2) if macro_f1 is not None else None,
            "approved_directional_trades": len(directional_records),
            "gross_win_rate_pct": round(
                sum(1 for value in trade_returns if value > 0)/len(trade_returns)*100.0, 2
            ) if trade_returns else None,
            "gross_average_trade_return_pct": round(sum(trade_returns)/len(trade_returns), 5)
                if trade_returns else None,
            "gross_compounded_return_pct": round((equity-1.0)*100.0, 4)
                if trade_returns else None,
            "gross_max_drawdown_pct": round(max_drawdown, 4) if trade_returns else None,
            "estimated_round_trip_cost_pct": estimated_round_trip_cost_pct,
            "net_win_rate_pct": round(sum(1 for value in net_returns if value > 0)/len(net_returns)*100.0, 2) if net_returns else None,
            "net_average_trade_return_pct": round(sum(net_returns)/len(net_returns), 5) if net_returns else None,
            "net_compounded_return_pct": round((net_equity-1.0)*100.0, 4) if net_returns else None,
            "net_max_drawdown_pct": round(net_max_drawdown, 4) if net_returns else None,
            "performance_note": "Net estimate subtracts 0.05% taker fee and 0.02% slippage per side; funding is excluded and actual execution may differ.",
            "status": "COLLECTING LIVE OUTCOMES" if len(evaluated) < 30 else "LIVE FEEDBACK SAMPLE"
        }

    ledger = {
        "version": 1,
        "last_updated": datetime.now(timezone.utc).isoformat(),
        "scoring_rule": "Each forecast is scored at its own horizon using a prediction-time ATR-scaled neutral threshold",
        "predictions": records
    }
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(ledger, handle, indent=2)
    return {
        "status": "ACTIVE",
        "method": "multi-horizon forecasts scored against subsequent closed 5m candles",
        "history_retained": len(records),
        "models": summary,
        "note": "Live outcomes are tracked for evaluation; this does not silently retrain or alter model weights."
    }



def fetch_macro_news_risk():
    """
    Multi-provider public headline risk scan. GDELT first, Google News RSS fallback.
    This is a WAIT-only risk filter, not a sentiment or price-direction model.
    """
    result = {
        "status": "UNAVAILABLE", "providers_attempted": [],
        "lookback_minutes": 60, "high_risk": False, "block_minutes": 30,
        "articles_checked": 0, "matched_events": [],
        "limitations": [
            "Headlines only; not a direct feed of Trump's social-media posts.",
            "Public news indexing can be delayed, incomplete or duplicated.",
            "A clear scan does not prove that no market-moving event exists."
        ]
    }
    impact_terms = (
        "war", "missile", "attack", "sanction", "tariff", "trump",
        "federal reserve", "fed", "rate hike", "rate cut", "inflation",
        "cpi", "hack", "exploit", "liquidation", "sec", "ban", "lawsuit",
        "etf", "crypto reserve", "bitcoin reserve", "china", "iran"
    )

    def add_article(title, domain, url, published_at, provider):
        title = str(title or "").strip()
        if not title:
            return
        lower = title.lower()
        hits = [term for term in impact_terms if term in lower]
        if not hits:
            return
        age = max(0.0, (datetime.now(timezone.utc)-published_at).total_seconds()/60.0) if published_at else None
        result["matched_events"].append({
            "title": title[:240], "domain": domain, "url": url,
            "published_at": published_at.isoformat() if published_at else None,
            "age_minutes": round(age, 1) if age is not None else None,
            "matched_terms": hits[:6], "provider": provider
        })

    # Provider 1: GDELT structured news index.
    gdelt_query = '(bitcoin OR BTC OR cryptocurrency OR crypto) AND (Trump OR tariff OR "Federal Reserve" OR Fed OR war OR missile OR attack OR sanctions OR hack OR exploit OR liquidation OR SEC OR regulation OR inflation OR CPI OR ETF)'
    try:
        result["providers_attempted"].append("GDELT DOC")
        params = urllib.parse.urlencode({
            "query": gdelt_query, "mode": "ArtList", "format": "json",
            "sort": "DateDesc", "maxrecords": 50, "timespan": "60min"
        })
        request = urllib.request.Request(
            "https://api.gdeltproject.org/api/v2/doc/doc?" + params,
            headers={"User-Agent": "BTC-Signal-Pro-Elite/6.1"}
        )
        with urllib.request.urlopen(request, timeout=7) as response:
            payload = json.loads(response.read().decode("utf-8"))
        articles = payload.get("articles", []) if isinstance(payload, dict) else []
        result["articles_checked"] += len(articles)
        for article in articles:
            published = None
            try:
                published = datetime.strptime(str(article.get("seendate","")), "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
            except Exception:
                pass
            add_article(article.get("title"), article.get("domain"), article.get("url"), published, "GDELT")
        result["provider_used"] = "GDELT DOC"
    except Exception as gdelt_error:
        result["gdelt_error"] = str(gdelt_error)[:160]

    # Provider 2: Google News RSS fallback, including Trump + macro/geopolitical queries.
    if not result.get("provider_used") or not result.get("matched_events"):
        try:
            result["providers_attempted"].append("Google News RSS")
            rss_query = '(Bitcoin OR BTC OR crypto) (Trump OR tariff OR "Federal Reserve" OR war OR sanctions OR hack OR liquidation OR SEC OR inflation OR ETF)'
            rss_url = "https://news.google.com/rss/search?" + urllib.parse.urlencode({
                "q": rss_query, "hl": "en-US", "gl": "US", "ceid": "US:en"
            })
            request = urllib.request.Request(
                rss_url, headers={"User-Agent": "Mozilla/5.0 BTC-Signal-Pro-Elite/6.1"}
            )
            with urllib.request.urlopen(request, timeout=8) as response:
                root = ET.fromstring(response.read())
            items = root.findall(".//item")
            result["articles_checked"] += len(items)
            for item in items:
                published = None
                try:
                    published = email.utils.parsedate_to_datetime(item.findtext("pubDate"))
                    if published.tzinfo is None:
                        published = published.replace(tzinfo=timezone.utc)
                    else:
                        published = published.astimezone(timezone.utc)
                except Exception:
                    pass
                source_node = item.find("source")
                add_article(
                    item.findtext("title"),
                    source_node.text if source_node is not None else "Google News",
                    item.findtext("link"), published, "Google News RSS"
                )
            result["provider_used"] = "Google News RSS"
        except Exception as rss_error:
            result["rss_error"] = str(rss_error)[:160]

    fresh = [item for item in result["matched_events"]
             if item.get("age_minutes") is not None and item["age_minutes"] <= 30]
    result["matched_events"] = sorted(
        result["matched_events"],
        key=lambda item: item.get("age_minutes") if item.get("age_minutes") is not None else 99999
    )[:20]
    # Retain a detected event across scheduled runs, so a later API timeout
    # cannot silently erase an active 30-minute risk window.
    previous_events = []
    try:
        with open(OUTPUT_FILE, "r", encoding="utf-8") as previous_file:
            previous_result = json.load(previous_file)
        previous_events = previous_result.get("macro_news_risk", {}).get("matched_events", [])
    except (OSError, ValueError, TypeError):
        previous_events = []
    known_keys = {
        (item.get("title"), item.get("published_at"))
        for item in result["matched_events"]
    }
    for item in previous_events:
        try:
            published = datetime.fromisoformat(str(item.get("published_at")))
            if published.tzinfo is None:
                published = published.replace(tzinfo=timezone.utc)
            age = max(0.0, (datetime.now(timezone.utc)-published).total_seconds()/60.0)
            key = (item.get("title"), item.get("published_at"))
            if age <= 30 and key not in known_keys:
                cached = dict(item)
                cached["age_minutes"] = round(age, 1)
                cached["cached_from_previous_run"] = True
                result["matched_events"].append(cached)
                known_keys.add(key)
        except Exception:
            continue
    fresh = [item for item in result["matched_events"]
             if item.get("age_minutes") is not None and item["age_minutes"] <= 30]
    result["matched_events"] = sorted(
        result["matched_events"],
        key=lambda item: item.get("age_minutes") if item.get("age_minutes") is not None else 99999
    )[:20]
    result["high_risk"] = bool(fresh)
    result["fresh_high_risk_count"] = len(fresh)
    result["status"] = (
        "HIGH_RISK_EVENT" if fresh else
        "CLEAR" if result.get("provider_used") else "UNAVAILABLE"
    )
    if fresh and not result.get("provider_used"):
        result["status"] = "CACHED_HIGH_RISK_EVENT"
    result["retrieved_at"] = datetime.now(timezone.utc).isoformat()
    return result




def adaptive_component_weights(path="prediction_feedback.json", minimum_samples=30, market_regime=None):
    """
    Learn bounded ensemble component weights from matured, out-of-sample forecasts.
    Uses a 30-sample neutral prior and only adapts after every component has
    enough evaluated history. This adjusts ensemble blending, not neural weights.
    """
    base = {
        "full_history_logistic": 0.35,
        "recent_regime_logistic": 0.20,
        "nearest_centroid": 0.20,
        "decision_stumps": 0.25
    }
    try:
        with open(path, "r", encoding="utf-8") as handle:
            ledger = json.load(handle)
        records = ledger.get("predictions", []) if isinstance(ledger, dict) else []
    except (OSError, ValueError, TypeError):
        records = []
    regime_counts = {
        name: sum(1 for item in records
                  if item.get("model") == name and item.get("status") == "EVALUATED"
                  and item.get("market_regime") == market_regime
                  and item.get("predicted_class") in CLASSES and item.get("actual_class") in CLASSES)
        for name in base
    } if market_regime else {}
    use_regime = bool(market_regime and all(
        count >= minimum_samples for count in regime_counts.values()
    ))
    details = {}
    ready = True
    raw = {}
    prior_n = 30
    prior_accuracy = 1.0 / len(CLASSES)
    for name, base_weight in base.items():
        evaluated = [
            item for item in records
            if item.get("model") == name and item.get("status") == "EVALUATED"
            and item.get("predicted_class") in CLASSES and item.get("actual_class") in CLASSES
            and (not use_regime or item.get("market_regime") == market_regime)
        ]
        count = len(evaluated)
        correct = sum(1 for item in evaluated if item.get("correct"))
        accuracy = correct / count if count else None
        details[name] = {
            "evaluated_predictions": count,
            "realized_accuracy_pct": round(accuracy * 100.0, 2) if accuracy is not None else None,
            "base_weight": base_weight
        }
        if count < minimum_samples:
            ready = False
        # Shrink small samples strongly toward the 3-class chance baseline.
        smoothed_accuracy = (correct + prior_n * prior_accuracy) / (count + prior_n)
        raw[name] = base_weight * max(0.75, min(1.25, smoothed_accuracy / prior_accuracy))
    if ready:
        total = sum(raw.values()) or 1.0
        weights = {name: value / total for name, value in raw.items()}
        status = "ADAPTIVE WEIGHTS ACTIVE"
    else:
        weights = dict(base)
        status = "COLLECTING COMPONENT OUTCOMES"
    return weights, {
        "status": ("REGIME-SPECIFIC ADAPTIVE WEIGHTS ACTIVE" if use_regime and ready else status),
        "market_regime": market_regime,
        "regime_specific_weights_active": use_regime and ready,
        "regime_sample_counts": regime_counts,
        "minimum_evaluated_predictions_per_component": minimum_samples,
        "weights_retrained": False,
        "method": "bounded reliability weighting with 30-sample neutral prior; chronological matured forecasts only",
        "component_history": details,
        "weights": {name: round(value, 4) for name, value in weights.items()},
        "note": "This safely adapts ensemble blending; it does not retrain the underlying neural-network weights."
    }


def apply_feedback_risk_gate(signal, feedback):
    """
    Conservative adaptive gate based on matured, out-of-sample approved-signal outcomes.
    It never changes model weights. It waits for 30 completed primary-ensemble trades.
    """
    model = feedback.get("models", {}).get("primary_ensemble", {})
    sample = int(model.get("approved_directional_trades", 0) or 0)
    avg_net = model.get("net_average_trade_return_pct")
    win_rate = model.get("net_win_rate_pct")
    gate = {
        "status": "COLLECTING OUTCOMES", "minimum_completed_trades": 30,
        "completed_trades": sample, "net_average_trade_return_pct": avg_net,
        "net_win_rate_pct": win_rate, "weights_retrained": False,
        "note": "Feedback changes risk permission only; it does not retrain neural-network weights."
    }
    if signal not in ("LONG", "SHORT"):
        gate["status"] = "NO DIRECTIONAL SIGNAL"
        return "WAIT", gate
    if sample < 30 or avg_net is None or win_rate is None:
        return signal, gate
    if float(avg_net) <= 0.0 or float(win_rate) < 45.0:
        gate["status"] = "BLOCKED — WEAK RECENT NET PERFORMANCE"
        gate["reason"] = "At least 30 matured primary signals exist, but net expectancy or win rate is below the safety floor."
        return "WAIT", gate
    gate["status"] = "PASSED"
    return signal, gate



def fetch_futures_microstructure():
    """Fetch public Binance USD-M Futures positioning and order-book context."""
    base = "https://fapi.binance.com"
    headers = {"User-Agent": "BTC-Signal-Pro-Elite/5.1"}
    def get(path, params=""):
        url = base + path + (("?" + params) if params else "")
        request = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(request, timeout=12) as response:
            return json.loads(response.read().decode("utf-8"))

    result = {
        "source": "Binance USD-M Futures public REST",
        "status": "PARTIAL", "api_key_required": False, "features": {},
        "limitations": [
            "Current and short-lookback context only; not historical training features.",
            "Taker buy/sell volume is a CVD proxy, not exchange-wide true CVD.",
            "REST order book is a snapshot, not a live order-book feed."
        ]
    }
    errors = []
    now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
    try:
        funding = get("/fapi/v1/fundingRate", "symbol=BTCUSDT&limit=12")
        if funding:
            rates = [float(item["fundingRate"]) for item in funding]
            rate = rates[-1]
            result["features"]["funding"] = {
                "latest_rate": rate, "latest_rate_pct": round(rate * 100, 5),
                "latest_time": int(funding[-1]["fundingTime"]),
                "latest_age_minutes": round((now_ms-int(funding[-1]["fundingTime"]))/60000, 1),
                "mean_last_12": sum(rates)/len(rates),
                "crowding": "LONGS_PAYING / LONG_CROWDING" if rate > 0.0001 else
                            "SHORTS_PAYING / SHORT_CROWDING" if rate < -0.0001 else "NEUTRAL"
            }
    except Exception as exc:
        errors.append("funding: " + str(exc)[:120])
    try:
        oi = get("/futures/data/openInterestHist", "symbol=BTCUSDT&period=5m&limit=30")
        if oi:
            values = [float(item["sumOpenInterestValue"]) for item in oi]
            change = (values[-1]/values[0]-1)*100 if values[0] else 0.0
            result["features"]["open_interest"] = {
                "latest_usdt_value": values[-1], "change_approx_145m_pct": round(change, 4),
                "direction": "RISING" if change > 0.25 else "FALLING" if change < -0.25 else "FLAT",
                "samples": len(values)
            }
    except Exception as exc:
        errors.append("open_interest_history: " + str(exc)[:120])
    try:
        taker = get("/futures/data/takerlongshortRatio", "symbol=BTCUSDT&period=5m&limit=30")
        if taker:
            buy = sum(float(item["buyVol"]) for item in taker)
            sell = sum(float(item["sellVol"]) for item in taker)
            ratio = buy/sell if sell > 0 else None
            imbalance = (buy-sell)/(buy+sell) if buy+sell > 0 else 0.0
            result["features"]["taker_flow"] = {
                "buy_volume": buy, "sell_volume": sell,
                "buy_sell_ratio": round(ratio, 4) if ratio is not None else None,
                "cvd_proxy_base_btc": round(buy-sell, 4),
                "buy_imbalance_pct": round(imbalance*100, 2),
                "bias": "BUY_DOMINANT" if imbalance > 0.08 else "SELL_DOMINANT" if imbalance < -0.08 else "BALANCED",
                "samples": len(taker)
            }
    except Exception as exc:
        errors.append("taker_flow: " + str(exc)[:120])
    try:
        premium = get("/fapi/v1/premiumIndex", "symbol=BTCUSDT")
        result["features"]["mark_premium"] = {
            "mark_price": float(premium["markPrice"]), "index_price": float(premium["indexPrice"]),
            "mark_index_basis_pct": round((float(premium["markPrice"])/float(premium["indexPrice"])-1)*100, 5),
            "next_funding_time": int(premium["nextFundingTime"])
        }
    except Exception as exc:
        errors.append("premium_index: " + str(exc)[:120])
    try:
        depth = get("/fapi/v1/depth", "symbol=BTCUSDT&limit=20")
        bids = sum(float(level[1]) for level in depth.get("bids", []))
        asks = sum(float(level[1]) for level in depth.get("asks", []))
        total = bids+asks
        imbalance = (bids-asks)/total if total else 0.0
        result["features"]["orderbook_snapshot"] = {
            "bid_quantity_top20": round(bids, 4), "ask_quantity_top20": round(asks, 4),
            "bid_ask_imbalance_pct": round(imbalance*100, 2),
            "bias": "BID_HEAVY" if imbalance > 0.12 else "ASK_HEAVY" if imbalance < -0.12 else "BALANCED",
            "last_update_id": depth.get("lastUpdateId")
        }
    except Exception as exc:
        errors.append("orderbook: " + str(exc)[:120])
    # Binance REST may be region-blocked (HTTP 451). Fill missing fields
    # from Bybit's public linear BTCUSDT endpoints; no credentials required.
    if len(result["features"]) < 5:
        def bybit_get(path, params):
            query = urllib.parse.urlencode(params)
            request = urllib.request.Request(
                "https://api.bybit.com" + path + "?" + query,
                headers={"User-Agent": "BTC-Signal-Pro-Elite/5.2"}
            )
            with urllib.request.urlopen(request, timeout=12) as response:
                payload = json.loads(response.read().decode("utf-8"))
            if payload.get("retCode") != 0:
                raise ValueError("Bybit API: " + str(payload.get("retMsg", "unknown error")))
            return payload.get("result", {})

        try:
            if "funding" not in result["features"]:
                payload = bybit_get("/v5/market/funding/history", {
                    "category": "linear", "symbol": "BTCUSDT", "limit": 12
                })
                items = list(reversed(payload.get("list", [])))
                if items:
                    rates = [float(item["fundingRate"]) for item in items]
                    rate = rates[-1]
                    result["features"]["funding"] = {
                        "latest_rate": rate, "latest_rate_pct": round(rate*100, 5),
                        "latest_time": int(items[-1]["fundingRateTimestamp"]),
                        "mean_last_12": sum(rates)/len(rates),
                        "crowding": "LONGS_PAYING / LONG_CROWDING" if rate > 0.0001 else
                                    "SHORTS_PAYING / SHORT_CROWDING" if rate < -0.0001 else "NEUTRAL",
                        "provider": "Bybit public linear"
                    }
        except Exception as exc:
            errors.append("bybit_funding: " + str(exc)[:120])
        try:
            if "open_interest" not in result["features"]:
                payload = bybit_get("/v5/market/open-interest", {
                    "category": "linear", "symbol": "BTCUSDT",
                    "intervalTime": "5min", "limit": 30
                })
                items = list(reversed(payload.get("list", [])))
                if items:
                    values = [float(item["openInterest"]) for item in items]
                    change = (values[-1]/values[0]-1)*100 if values[0] else 0.0
                    result["features"]["open_interest"] = {
                        "latest_contracts": values[-1],
                        "change_approx_145m_pct": round(change, 4),
                        "direction": "RISING" if change > 0.25 else "FALLING" if change < -0.25 else "FLAT",
                        "samples": len(values), "provider": "Bybit public linear"
                    }
        except Exception as exc:
            errors.append("bybit_open_interest: " + str(exc)[:120])
        try:
            if "taker_flow" not in result["features"]:
                payload = bybit_get("/v5/market/recent-trade", {
                    "category": "linear", "symbol": "BTCUSDT", "limit": 1000
                })
                trades = payload.get("list", [])
                buy = sum(float(item["size"]) for item in trades if item.get("side") == "Buy")
                sell = sum(float(item["size"]) for item in trades if item.get("side") == "Sell")
                total = buy + sell
                imbalance = (buy-sell)/total if total else 0.0
                result["features"]["taker_flow"] = {
                    "buy_volume": buy, "sell_volume": sell,
                    "cvd_proxy_base_btc": round(buy-sell, 4),
                    "buy_imbalance_pct": round(imbalance*100, 2),
                    "bias": "BUY_DOMINANT" if imbalance > 0.08 else "SELL_DOMINANT" if imbalance < -0.08 else "BALANCED",
                    "samples": len(trades), "window": "latest 1000 public trades",
                    "provider": "Bybit public linear"
                }
        except Exception as exc:
            errors.append("bybit_taker_flow: " + str(exc)[:120])
        try:
            if "mark_premium" not in result["features"]:
                payload = bybit_get("/v5/market/tickers", {
                    "category": "linear", "symbol": "BTCUSDT"
                })
                items = payload.get("list", [])
                if items:
                    item = items[0]
                    mark, index = float(item["markPrice"]), float(item["indexPrice"])
                    result["features"]["mark_premium"] = {
                        "mark_price": mark, "index_price": index,
                        "mark_index_basis_pct": round((mark/index-1)*100, 5) if index else None,
                        "funding_rate": float(item.get("fundingRate", 0)),
                        "provider": "Bybit public linear"
                    }
        except Exception as exc:
            errors.append("bybit_ticker: " + str(exc)[:120])
        try:
            if "orderbook_snapshot" not in result["features"]:
                payload = bybit_get("/v5/market/orderbook", {
                    "category": "linear", "symbol": "BTCUSDT", "limit": 50
                })
                book = payload
                bids = sum(float(level[1]) for level in book.get("b", []))
                asks = sum(float(level[1]) for level in book.get("a", []))
                total = bids + asks
                imbalance = (bids-asks)/total if total else 0.0
                result["features"]["orderbook_snapshot"] = {
                    "bid_quantity_top50": round(bids, 4),
                    "ask_quantity_top50": round(asks, 4),
                    "bid_ask_imbalance_pct": round(imbalance*100, 2),
                    "bias": "BID_HEAVY" if imbalance > 0.12 else "ASK_HEAVY" if imbalance < -0.12 else "BALANCED",
                    "provider": "Bybit public linear"
                }
        except Exception as exc:
            errors.append("bybit_orderbook: " + str(exc)[:120])

    # Third public fallback: Deribit BTC perpetual. These are cross-exchange
    # context features and are explicitly labeled; never presented as Binance OI/CVD.
    if len(result["features"]) < 5:
        def deribit_get(method, params):
            query = urllib.parse.urlencode(params)
            request = urllib.request.Request(
                "https://www.deribit.com/api/v2/public/" + method + "?" + query,
                headers={"User-Agent": "BTC-Signal-Pro-Elite/6.2"}
            )
            with urllib.request.urlopen(request, timeout=9) as response:
                payload = json.loads(response.read().decode("utf-8"))
            if payload.get("error"):
                raise ValueError(str(payload["error"])[:160])
            return payload.get("result")

        try:
            if "open_interest" not in result["features"] or "mark_premium" not in result["features"]:
                summaries = deribit_get("get_book_summary_by_instrument", {
                    "instrument_name": "BTC-PERPETUAL"
                }) or []
                if summaries:
                    item = summaries[0]
                    if "open_interest" not in result["features"] and item.get("open_interest") is not None:
                        result["features"]["open_interest"] = {
                            "latest_contracts": float(item["open_interest"]),
                            "direction": "UNAVAILABLE — SINGLE DERIBIT SNAPSHOT",
                            "samples": 1, "provider": "Deribit BTC perpetual",
                            "note": "Open-interest level only; no historical change inferred."
                        }
                    if "mark_premium" not in result["features"] and item.get("mark_price") and item.get("index_price"):
                        mark, index = float(item["mark_price"]), float(item["index_price"])
                        result["features"]["mark_premium"] = {
                            "mark_price": mark, "index_price": index,
                            "mark_index_basis_pct": round((mark/index-1.0)*100, 5),
                            "funding_rate_8h": item.get("funding_8h"),
                            "provider": "Deribit BTC perpetual"
                        }
        except Exception as exc:
            errors.append("deribit_summary: " + str(exc)[:120])
        try:
            if "funding" not in result["features"]:
                end_ms = int(datetime.now(timezone.utc).timestamp()*1000)
                history = deribit_get("get_funding_rate_history", {
                    "instrument_name": "BTC-PERPETUAL",
                    "start_timestamp": end_ms-24*60*60*1000,
                    "end_timestamp": end_ms
                }) or []
                if history:
                    last = history[-1]
                    rate = float(last.get("interest_8h", last.get("interest_1h", 0.0)))
                    result["features"]["funding"] = {
                        "latest_rate": rate, "latest_rate_pct": round(rate*100, 5),
                        "latest_time": int(last.get("timestamp", end_ms)),
                        "mean_last_12": round(sum(float(x.get("interest_8h", x.get("interest_1h", 0.0))) for x in history[-12:])/min(12,len(history)), 8),
                        "crowding": "LONGS_PAYING / LONG_CROWDING" if rate > 0.0001 else
                                    "SHORTS_PAYING / SHORT_CROWDING" if rate < -0.0001 else "NEUTRAL",
                        "provider": "Deribit BTC perpetual"
                    }
        except Exception as exc:
            errors.append("deribit_funding: " + str(exc)[:120])
        try:
            if "taker_flow" not in result["features"]:
                payload = deribit_get("get_last_trades_by_instrument", {
                    "instrument_name": "BTC-PERPETUAL", "count": 1000
                }) or {}
                trades = payload.get("trades", []) if isinstance(payload, dict) else []
                buy = sum(float(item.get("amount", 0.0)) for item in trades if item.get("direction") == "buy")
                sell = sum(float(item.get("amount", 0.0)) for item in trades if item.get("direction") == "sell")
                total = buy + sell
                imbalance = (buy-sell)/total if total else 0.0
                result["features"]["taker_flow"] = {
                    "buy_amount_contract_units": buy, "sell_amount_contract_units": sell,
                    "buy_sell_ratio": round(buy/sell, 4) if sell else None,
                    "buy_imbalance_pct": round(imbalance*100, 2),
                    "bias": "BUY_DOMINANT" if imbalance > 0.08 else "SELL_DOMINANT" if imbalance < -0.08 else "BALANCED",
                    "samples": len(trades), "window": "latest 1000 Deribit BTC perpetual trades",
                    "provider": "Deribit BTC perpetual",
                    "note": "Cross-exchange contract-amount flow proxy, not Binance BTC spot CVD."
                }
        except Exception as exc:
            errors.append("deribit_taker_flow: " + str(exc)[:120])
        try:
            if "orderbook_snapshot" not in result["features"]:
                book = deribit_get("get_order_book", {
                    "instrument_name": "BTC-PERPETUAL", "depth": 5
                }) or {}
                bids = sum(float(level[1]) for level in book.get("bids", []))
                asks = sum(float(level[1]) for level in book.get("asks", []))
                total = bids + asks
                imbalance = (bids-asks)/total if total else 0.0
                result["features"]["orderbook_snapshot"] = {
                    "bid_quantity_contract_units_top5": round(bids, 4),
                    "ask_quantity_contract_units_top5": round(asks, 4),
                    "bid_ask_imbalance_pct": round(imbalance*100, 2),
                    "bias": "BID_HEAVY" if imbalance > 0.12 else "ASK_HEAVY" if imbalance < -0.12 else "BALANCED",
                    "provider": "Deribit BTC perpetual",
                    "note": "Cross-exchange snapshot; not Binance order-book depth."
                }
        except Exception as exc:
            errors.append("deribit_orderbook: " + str(exc)[:120])

    providers = sorted({
        value.get("provider", "Binance public USD-M")
        for key, value in result["features"].items()
        if isinstance(value, dict) and key != "positioning_interpretation"
    })
    result["source"] = " + ".join(providers) if providers else "Public derivatives APIs unavailable"
    features = result["features"]
    oi_dir = features.get("open_interest", {}).get("direction")
    flow_bias = features.get("taker_flow", {}).get("bias")
    funding_bias = features.get("funding", {}).get("crowding")
    if oi_dir == "RISING" and flow_bias == "BUY_DOMINANT":
        squeeze = "POTENTIAL_LONG_BUILDUP"
    elif oi_dir == "RISING" and flow_bias == "SELL_DOMINANT":
        squeeze = "POTENTIAL_SHORT_BUILDUP"
    elif oi_dir == "FALLING":
        squeeze = "DELEVERAGING_OR_POSITION_CLOSING"
    else:
        squeeze = "NO_CLEAR_BUILDUP"
    features["positioning_interpretation"] = {
        "open_interest": oi_dir or "UNAVAILABLE",
        "taker_flow": flow_bias or "UNAVAILABLE",
        "funding_crowding": funding_bias or "UNAVAILABLE",
        "squeeze_context": squeeze,
        "note": "Position buildup is not proof of an imminent liquidation or squeeze."
    }
    result["errors"] = errors
    available_context_fields = sum(
        1 for key in ("funding", "open_interest", "taker_flow", "mark_premium", "orderbook_snapshot")
        if key in features
    )
    result["available_context_fields"] = available_context_fields
    if "Deribit BTC perpetual" in result["source"]:
        result["limitations"].append(
            "Deribit fallback fields are cross-exchange BTC perpetual context, not Binance BTCUSDT measurements."
        )
    result["status"] = (
        "AVAILABLE" if available_context_fields == 5 else
        "PARTIAL" if available_context_fields > 0 else "UNAVAILABLE"
    )
    result["retrieved_at"] = datetime.now(timezone.utc).isoformat()
    return result



def evaluate_validation_gate(validation, futures_source_gate):
    """Require out-of-sample profitability evidence before allowing directional calls."""
    backtest = validation.get("cost_aware_backtest") or {}
    trades = int(backtest.get("trades") or 0)
    average_net = backtest.get("average_net_trade_return_pct")
    net_win_rate = backtest.get("estimated_net_win_rate_pct")
    checks = {
        "futures_source_passed": bool(futures_source_gate),
        "accuracy_passed": validation.get("accuracy", 0) >= 38.0,
        "macro_f1_passed": validation.get("macro_f1", 0) >= 30.0,
        "majority_baseline_passed": validation.get("accuracy", 0) > validation.get("majority_class_baseline_pct", 100),
        "minimum_backtest_trades_passed": trades >= 30,
        "minimum_out_of_sample_samples_passed": int(validation.get("out_of_sample_samples") or 0) >= 300,
        "positive_average_net_return_passed": isinstance(average_net, (int, float)) and average_net > 0,
        "net_win_rate_passed": isinstance(net_win_rate, (int, float)) and net_win_rate >= 50.0,
        "short_direction_passed": (
            int((backtest.get("directional_performance") or {}).get("SHORT", {}).get("trades") or 0) >= 10
            and isinstance((backtest.get("directional_performance") or {}).get("SHORT", {}).get("average_net_trade_return_pct"), (int, float))
            and (backtest.get("directional_performance") or {}).get("SHORT", {}).get("average_net_trade_return_pct") > 0
            and isinstance((backtest.get("directional_performance") or {}).get("SHORT", {}).get("net_win_rate_pct"), (int, float))
            and (backtest.get("directional_performance") or {}).get("SHORT", {}).get("net_win_rate_pct") >= 50.0
        ),
        "long_direction_passed": (
            int((backtest.get("directional_performance") or {}).get("LONG", {}).get("trades") or 0) >= 10
            and isinstance((backtest.get("directional_performance") or {}).get("LONG", {}).get("average_net_trade_return_pct"), (int, float))
            and (backtest.get("directional_performance") or {}).get("LONG", {}).get("average_net_trade_return_pct") > 0
            and isinstance((backtest.get("directional_performance") or {}).get("LONG", {}).get("net_win_rate_pct"), (int, float))
            and (backtest.get("directional_performance") or {}).get("LONG", {}).get("net_win_rate_pct") >= 50.0
        ),
    }
    return all(checks.values()), {
        "checks": checks,
        "backtest_trade_count": trades,
        "minimum_backtest_trades": 30,
        "out_of_sample_samples": int(validation.get("out_of_sample_samples") or 0),
        "minimum_out_of_sample_samples": 300,
        "average_net_trade_return_pct": average_net,
        "estimated_net_win_rate_pct": net_win_rate,
        "decision": "directional signals allowed" if all(checks.values()) else "WAIT only — profitability evidence insufficient",
    }


def main():
    print("BTC Signal Pro Elite - Advanced ML starting...")
    futures_microstructure = fetch_futures_microstructure()
    print("Futures microstructure status:", futures_microstructure.get("status"))
    macro_news_risk = fetch_macro_news_risk()
    print("Macro news risk status:", macro_news_risk.get("status"))
    data = {}
    source = "Binance USD-M Futures public klines"
    symbol = "BTC/USDT"
    data_source_by_tf = {}
    for tf in INTERVALS:
        print(f"Loading latest Binance USD-M Futures {tf} candles...")
        try:
            data[tf] = get_binance_data(tf)
            data_source_by_tf[tf] = "Binance USD-M Futures"
        except Exception as futures_error:
            print(f"Binance Futures unavailable for {tf}: {futures_error}")
            print(f"Trying Bybit BTCUSDT linear Futures {tf} candles...")
            try:
                data[tf] = get_bybit_data(tf)
                data_source_by_tf[tf] = "Bybit BTCUSDT Linear Futures"
            except Exception as bybit_error:
                print(f"Bybit Futures unavailable for {tf}: {bybit_error}")
                print(f"Trying OKX BTC-USDT-SWAP perpetual {tf} candles...")
                try:
                    data[tf] = get_okx_data(tf)
                    data_source_by_tf[tf] = "OKX BTC-USDT-SWAP Futures"
                except Exception as okx_error:
                    print(f"OKX Futures unavailable for {tf}: {okx_error}")
                    interval_minutes = INTERVALS[tf]
                    print(f"Trying Kraken public BTC/USD {interval_minutes}m candles as a non-Futures research fallback...")
                    try:
                        data[tf] = get_kraken_data(interval_minutes)
                        data_source_by_tf[tf] = "Kraken BTC/USD Spot"
                    except Exception as fallback_error:
                        raise RuntimeError(
                            f"No fresh market data for {tf}. Binance Futures: {futures_error}; "
                            f"Bybit Futures: {bybit_error}; OKX Futures: {okx_error}; Kraken Spot: {fallback_error}"
                        ) from fallback_error
    used_sources = sorted(set(data_source_by_tf.values()))
    source = " + ".join(used_sources) + " public OHLC candles"
    if len(used_sources) > 1:
        print(f"Mixed market data sources by timeframe: {data_source_by_tf}")
    else:
        print(f"Market data source: {source}")
    latest_candle_time = data["5m"][-1]["time"]
    data_age_minutes = round((datetime.now(timezone.utc).timestamp() * 1000 - latest_candle_time) / 60000, 2)
    if data_age_minutes > 15:
        raise ValueError(f"STALE DATA BLOCK: 5m model input is {data_age_minutes} minutes old")
    prepared = {tf: precompute_candle_features(candles) for tf, candles in data.items()}
    rows, labels, primary_forward_returns = build_dataset(data, prepared, include_forward_returns=True)
    lstm_rows, lstm_labels, historical_derivatives = build_lstm_derivatives_dataset(data, prepared)
    print("Historical derivatives LSTM dataset:", historical_derivatives.get("status"), historical_derivatives.get("samples"))
    tradeflow_rows, tradeflow_labels, historical_tradeflow = build_lstm_tradeflow_dataset(
        data, prepared, days=3
    )
    print("Historical taker-flow LSTM dataset:", historical_tradeflow.get("status"), historical_tradeflow.get("samples"))
    if len(rows) < 250:
        raise ValueError(f"Not enough aligned multi-timeframe samples: {len(rows)}")
    validation, folds = walk_forward_validate(rows, labels, primary_forward_returns)
    final_calibration_report = wait_threshold_calibration_report(rows, labels, primary_forward_returns)
    final_wait_threshold = final_calibration_report["selected_threshold"]
    final_model = train_ensemble(rows, labels)
    class_counts = [max(1, labels.count(k)) for k in range(len(CLASSES))]
    class_weights = [min(2.5, len(labels) / (len(CLASSES) * count)) for count in class_counts]
    latest = combined_features(data, len(data["5m"]) - 1, prepared)
    if latest is None:
        raise ValueError("Could not build latest multi-timeframe features.")
    model_probabilities = {
        "full_history_logistic": predict(final_model["full_history"], latest),
        "recent_regime_logistic": predict(final_model["recent_regime"], latest),
        "nearest_centroid": predict_centroid(final_model["centroid"], latest),
        "decision_stumps": predict_stumps(final_model["stumps"], latest)
    }
    regime_analysis = advanced_regime(data)
    adaptive_weights, adaptive_learning = adaptive_component_weights(
        market_regime=regime_analysis.get("regime")
    )
    production_weights = {
        "full_history_logistic": 0.35, "recent_regime_logistic": 0.20,
        "nearest_centroid": 0.20, "decision_stumps": 0.25
    }
    # Production and walk-forward validation must use identical ensemble weights.
    # Feedback-derived weights stay diagnostic until chronologically validated.
    scores = predict_ensemble(final_model, latest)
    adaptive_learning["application_status"] = (
        "CANDIDATE ONLY — adaptive weights are not applied until their "
        "chronological walk-forward performance is validated."
    )
    breakout_squeeze_analysis = advanced_breakout_squeeze(data)
    horizon_forecasts = advanced_horizon_models(data, prepared)
    temporal_model = temporal_sequence_forecast(rows, labels, sequence_length=12)
    if lstm_rows:
        lstm_feature_mode = "HISTORICAL_OI_FUNDING_PLUS_MARKET"
        lstm_training_rows, lstm_training_labels = lstm_rows, lstm_labels
    else:
        lstm_feature_mode = "MARKET_PLUS_TAKER_FLOW_FEATURES"
        lstm_training_rows, lstm_training_labels = tradeflow_rows, tradeflow_labels
    feedback_test_samples = max(60, int(max(0, len(lstm_training_rows) - 24) * 0.20))
    feedback_cutoff_time = latest_candle_time - feedback_test_samples * INTERVALS["5m"] * 60_000
    matured_lstm_feedback, matured_lstm_feedback_report = load_matured_lstm_feedback(
        feature_mode=lstm_feature_mode, sequence_length=24,
        feature_count=len(lstm_training_rows[0]) if lstm_training_rows else None,
        before_time_ms=feedback_cutoff_time
    )
    lstm_model = lstm_sequence_forecast(
        lstm_training_rows, lstm_training_labels, sequence_length=24,
        feedback_examples=matured_lstm_feedback
    )
    lstm_model["matured_feedback_training"] = matured_lstm_feedback_report
    lstm_model["feature_mode"] = lstm_feature_mode
    lstm_model["derivatives_dataset_status"] = historical_derivatives.get("status")
    lstm_model["historical_tradeflow_dataset"] = historical_tradeflow
    lstm_model["historical_tradeflow_dataset_status"] = historical_tradeflow.get("status")
    lstm_model["walk_forward_validation"] = lstm_walk_forward_validate(
        lstm_training_rows, lstm_training_labels, sequence_length=24, folds=2
    )
    temporal_horizons = temporal_sequence_horizon_forecasts(data, prepared, sequence_length=12)
    tree_ensemble = advanced_tree_ensemble(data, prepared)
    # Keep the primary decision path identical to the one measured by
    # walk_forward_validate(). The tree ensemble is displayed as an independent
    # forecast only until it is included in the same chronological backtest.
    tree_blend_applied = False
    tree_blend_status = (
        "DISABLED: tree forecasts are shown separately and are not blended into "
        "the primary signal because the current primary walk-forward backtest "
        "does not evaluate that blend."
    )
    best = max(range(3), key=lambda k: scores[k])
    ordered = sorted(scores, reverse=True)
    margin = ordered[0] - ordered[1]
    calibrated_class = predict_actionable_class(scores, final_wait_threshold)
    # Never publish a BTC/USDT Futures directional call from Spot-proxy training data.
    futures_source_gate = "Futures" in str(source) and "Spot" not in str(source)
    validation_gate, validation_gate_report = evaluate_validation_gate(validation, futures_source_gate)
    # Persist the trained, JSON-serializable primary ensemble separately from its
    # historical metrics. The live workflow can then refresh predictions every
    # market cycle without retraining the entire model or reusing stale prices.
    model_bundle = {
        "bundle_version": 1,
        "trained_at": datetime.now(timezone.utc).isoformat(),
        "model_version": "4.8-causal-macd-bundle",
        "ensemble": final_model,
        "wait_probability_threshold": final_wait_threshold,
        "wait_threshold_calibration": final_calibration_report,
        "validation_gate": {"passed": validation_gate, **validation_gate_report},
        "walk_forward_metrics": validation,
        "training_data_source": source,
        "training_data_source_by_timeframe": data_source_by_tf,
        "training_symbol": "BTC/USD" if any("Spot" in item for item in used_sources) else symbol,
        "feature_timeframes": list(INTERVALS.keys()),
        "feature_version": FEATURE_VERSION
    }
    with open(MODEL_BUNDLE_FILE, "w", encoding="utf-8") as bundle_file:
        json.dump(model_bundle, bundle_file, indent=2)
    # Backtest, calibration and live output now share one actionable decision rule.
    signal = CLASSES[calibrated_class] if validation_gate else "WAIT"
    trend_alignment = multi_timeframe_trend_alignment(data)
    alignment_veto = None
    if signal == "LONG" and trend_alignment["bearish_timeframes"] >= 3 and trend_alignment["bearish_timeframes"] > trend_alignment["bullish_timeframes"]:
        signal = "WAIT"
        alignment_veto = "LONG blocked: at least 3 timeframes have bearish EMA structure."
    elif signal == "SHORT" and trend_alignment["bullish_timeframes"] >= 3 and trend_alignment["bullish_timeframes"] > trend_alignment["bearish_timeframes"]:
        signal = "WAIT"
        alignment_veto = "SHORT blocked: at least 3 timeframes have bullish EMA structure."
    temporal_veto = None
    if signal in ("LONG", "SHORT") and temporal_model.get("signal") in ("LONG", "SHORT") and temporal_model["signal"] != signal:
        signal = "WAIT"
        temporal_veto = "Primary signal conflicts with the independently validated temporal neural model."
    lstm_veto = None
    if signal in ("LONG", "SHORT") and lstm_model.get("signal") in ("LONG", "SHORT") and lstm_model["signal"] != signal:
        signal = "WAIT"
        lstm_veto = "Primary signal conflicts with the independently validated recurrent LSTM model."
    valid_horizon_signals = {
        f"classic_{timeframe}": forecast.get("signal")
        for timeframe, forecast in horizon_forecasts.items()
        if isinstance(forecast, dict) and forecast.get("signal") in ("LONG", "SHORT")
    }
    valid_horizon_signals.update({
        f"temporal_{timeframe}": forecast.get("signal")
        for timeframe, forecast in temporal_horizons.get("forecasts", {}).items()
        if isinstance(forecast, dict) and forecast.get("signal") in ("LONG", "SHORT")
    })
    opposite_horizon_signals = [
        timeframe for timeframe, forecast_signal in valid_horizon_signals.items()
        if signal in ("LONG", "SHORT") and forecast_signal != signal
    ]
    horizon_consensus_veto = None
    if signal in ("LONG", "SHORT") and len(opposite_horizon_signals) >= 2:
        signal = "WAIT"
        horizon_consensus_veto = (
            "Directional signal blocked: at least two independently validated "
            "forecast horizons disagree."
        )
    horizon_consensus = {
        "validated_directional_forecasts": valid_horizon_signals,
        "opposite_horizons_to_primary": opposite_horizon_signals,
        "opposite_horizon_count": len(opposite_horizon_signals),
        "veto_threshold": 2,
        "veto_reason": horizon_consensus_veto,
        "note": "Only horizons passing their own validation gate are counted; this is a conflict filter, not a guarantee."
    }
    news_event_veto = None
    if signal in ("LONG", "SHORT") and macro_news_risk.get("status") != "CLEAR":
        signal = "WAIT"
        if macro_news_risk.get("high_risk"):
            news_event_veto = "Directional signal blocked for at least 30 minutes due to fresh BTC-relevant macro/geopolitical headlines."
        else:
            news_event_veto = "Directional signal blocked because the news-risk feed is unavailable or not confirmed clear; no blind entry while event coverage is missing."
    model_votes = {name: CLASSES[max(range(3), key=lambda k: probs[k])] for name, probs in model_probabilities.items()}
    result = {
        "system": "BTC Signal Pro Elite Advanced ML",
        "model": "Four-model vote: full-history logistic, recent-regime logistic, nearest-centroid and decision-stump ensemble",
        "model_version": "4.6-causal-market-context",
        "data_source": source,
        "data_source_by_timeframe": data_source_by_tf,
        "symbol": "BTC/USD" if any("Spot" in item for item in used_sources) else symbol,
        "quote_asset_note": ("Kraken BTC/USD Spot is a research proxy and is not equivalent to perpetual Futures." if any("Spot" in x for x in used_sources) else ("OKX BTC-USDT-SWAP and/or Binance USD-M BTCUSDT perpetual Futures data; cross-exchange prices may differ." if any("OKX" in x for x in used_sources) else "Binance USD-M BTCUSDT Futures market data.")),
        "base_interval": "5m",
        "feature_timeframes": list(INTERVALS.keys()),
        "signal": signal,
        "class_scores": {name: round(scores[i] * 100, 2) for i, name in enumerate(CLASSES)},
        "individual_model_votes": model_votes,
        "individual_model_scores": {name: {cls: round(probs[i] * 100, 2) for i, cls in enumerate(CLASSES)} for name, probs in model_probabilities.items()},
        "confidence_score": round(scores[best] * 100, 2),
        "confidence_margin": round(margin * 100, 2),
        "wait_probability_threshold": final_wait_threshold,
        "wait_threshold_calibration": final_calibration_report,
        "ensemble_configuration": {"models": ["full_history_logistic", "recent_regime_logistic", "nearest_centroid", "decision_stumps"], "weights": production_weights, "candidate_adaptive_weights": adaptive_weights, "adaptive_weights_applied": False, "recent_training_window": final_model["recent_window"]},
        "adaptive_learning": adaptive_learning,
        "walk_forward_metrics": validation,
        "validation_gate": {"passed": validation_gate, "futures_source_required": True, "minimum_accuracy_pct": 38.0, "minimum_macro_f1_pct": 30.0, "must_beat_majority_baseline": True, "profitability_evidence_required": True, **validation_gate_report},
        "futures_microstructure": futures_microstructure,
        "macro_news_risk": macro_news_risk,
        "news_event_veto": news_event_veto,
        "historical_derivatives_training": historical_derivatives,
        "advanced_intelligence": {"market_regime": regime_analysis, "breakout_squeeze_analysis": breakout_squeeze_analysis, "multi_timeframe_trend_alignment": trend_alignment, "alignment_veto": alignment_veto, "multi_horizon_forecasts": horizon_forecasts, "multi_horizon_consensus": horizon_consensus, "temporal_sequence_model": temporal_model, "lstm_sequence_model": lstm_model, "temporal_sequence_horizons": temporal_horizons, "temporal_model_veto": temporal_veto, "lstm_model_veto": lstm_veto, "tree_ensemble": tree_ensemble, "tree_blend_applied_to_primary_signal": tree_blend_applied, "tree_blend_status": tree_blend_status, "method": "2-layer recurrent PyTorch LSTM on 24 ordered candles + temporal MLP + four-horizon chronological ML + Random Forest + gradient boosting + neural MLP + XGBoost (when installed) + volatility regime + liquidity sweep detector"},
        "walk_forward_folds": folds,
        "training_samples": len(rows),
        "label_distribution": {name: labels.count(i) for i, name in enumerate(CLASSES)},
        "training_class_weights": {name: weight for name, weight in zip(CLASSES, class_weights)},
        "recency_weighting": {"method": "exponential", "half_life_training_samples": 1800},
        "future_horizon": f"{FUTURE_CANDLES} candles / 15 minutes",
        "neutral_threshold_pct": MOVE_THRESHOLD * 100,
        "labeling_method": "volatility-adaptive ATR neutral band",
        "feature_engineering": {"version": FEATURE_VERSION, "added_features_per_timeframe": ["ATR percent", "20-candle range percent", "20-candle close location", "candle body/range", "upper wick/range", "lower wick/range", "12-candle realized volatility", "24-candle realized volatility", "recent-vs-baseline volume acceleration", "normalized MACD line", "normalized MACD histogram", "3-candle RSI momentum"], "lookahead_free": True},
        "label_threshold": {
            "formula": "max(0.18%, 20% of trailing 14-candle ATR as a fraction of price)",
            "horizon_candles": FUTURE_CANDLES,
            "lookahead_free": True
        },
        "last_price": data["5m"][-1]["close"],
        "last_candle_time": data["5m"][-1]["time"],
        "data_freshness": {
            "status": "FRESH",
            "latest_5m_candle_age_minutes": data_age_minutes,
            "latest_5m_candle_time": datetime.fromtimestamp(latest_candle_time / 1000, timezone.utc).isoformat(),
            "source_by_timeframe": data_source_by_tf,
            "max_allowed_age_minutes": 15
        },
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "_feedback_training_sequence": [list(map(float, row)) for row in lstm_training_rows[-24:]] if len(lstm_training_rows) >= 24 else None,
        "_feedback_feature_mode": lstm_feature_mode,
        "history_depth_pages": {"5m": 20, "15m": 16, "1h": 12, "4h": 10, "1d": 8},
        "limitations": [
            "The actual training venue is recorded in data_source and source_by_timeframe. Spot/proxy candles are not equivalent to perpetual Futures and cannot pass the Futures authorization gate. Funding, open interest, CVD, order book and liquidation remain separate confluence inputs.",
            "Class scores are model scores, not calibrated real-world win probabilities.",
            "Walk-forward metrics are historical diagnostics, not guarantees of future performance."
        ]
    }
    # Resolve matured feedback first without recording the current primary
    # forecast as a trade. Then apply the adaptive gate and persist the final
    # approved signal, so blocked entries are never counted as executed trades.
    feedback_preview = dict(result)
    feedback_preview["class_scores"] = {}
    feedback_preview["signal"] = "WAIT"
    feedback_summary = update_prediction_feedback(data, feedback_preview)
    signal_before_feedback_gate = result.get("signal", "WAIT")
    feedback_signal, feedback_gate = apply_feedback_risk_gate(
        signal_before_feedback_gate, feedback_summary
    )
    result["signal"] = feedback_signal
    result["prediction_feedback"] = update_prediction_feedback(data, result)
    result["feedback_adaptive_gate"] = feedback_gate
    result.pop("_feedback_training_sequence", None)
    result.pop("_feedback_feature_mode", None)
    with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
        json.dump(result, f, indent=2)
    print(json.dumps(result, indent=2))
    print(f"Saved result to {OUTPUT_FILE}")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print("AI MODEL ERROR:", str(exc))
        raise