#!/usr/bin/env python3
"""24/7 signal-only runner: periodic derivatives/news monitor + persistent liquidation WS + dashboard."""
import json, os, subprocess, sys, threading, time
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from datetime import datetime, timezone
from pathlib import Path
import websocket
from runner_safety import publish_wait_override

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "liquidation_data.json"
URL = "wss://fstream.binance.com/ws/btcusdt@forceOrder"
lock = threading.Lock()
status = {"connected": False, "connected_since": None, "heartbeat_at": None, "last_message": None, "last_error": None, "market_ok": False, "market_updated_at": None}
try:
    existing = json.loads(OUT.read_text(encoding="utf-8")) if OUT.exists() else {}
    events = [item for item in existing.get("events", [])
              if isinstance(item, dict) and item.get("time") is not None]
    events = events[-500:]
except (OSError, ValueError, TypeError):
    events = []

def utc():
    return datetime.now(timezone.utc).isoformat()

def save_liquidations():
    with lock:
        snapshot = list(events[-500:])
        connected = status["connected"]
        last_message = status["last_message"]
        heartbeat_at = status["heartbeat_at"]
        connected_since = status["connected_since"]
        last_error = status["last_error"]
    long_usd = sum(x["notional_usdt"] for x in snapshot if x["side"] == "SELL")
    short_usd = sum(x["notional_usdt"] for x in snapshot if x["side"] == "BUY")
    data = {
        "available": connected, "connected": connected, "continuous": bool(connected),
        "status": "CONNECTED" if connected else "DISCONNECTED",
        "source": "Binance USD-M forceOrder WebSocket",
        "generated_at": utc(), "last_message_at": last_message,
        "heartbeat_at": heartbeat_at, "connected_since": connected_since,
        "event_count": len(snapshot),
        "retained_session_events": len(snapshot),
        "last_event_time": snapshot[-1].get("time") if snapshot else None,
        "long_liquidation_notional_usdt": round(long_usd, 2),
        "short_liquidation_notional_usdt": round(short_usd, 2),
        "events": snapshot[-100:], "last_error": last_error,
        "warning": "Binance forceOrder is a public stream of sampled liquidation orders, not a complete market-wide liquidation tape."
    }
    tmp = OUT.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    tmp.replace(OUT)

def on_open(ws):
    with lock:
        status["connected"] = True
        status["connected_since"] = utc()
        status["heartbeat_at"] = utc()
        status["last_error"] = None
    save_liquidations()
    print("Liquidation WebSocket connected", flush=True)

def on_message(ws, message):
    try:
        order = json.loads(message).get("o", {})
        price = float(order.get("ap", 0) or 0)
        qty = float(order.get("q", 0) or 0)
        item = {"time": order.get("T"), "side": order.get("S"),
                "price": price, "quantity": qty, "notional_usdt": price * qty}
        with lock:
            events.append(item)
            del events[:-500]
            status["last_message"] = utc()
        save_liquidations()
    except Exception as exc:
        with lock:
            status["last_error"] = str(exc)[:180]

def on_error(ws, error):
    with lock:
        status["last_error"] = str(error)[:180]
    print("Liquidation WebSocket warning:", str(error)[:180], flush=True)

def on_close(ws, code, message):
    with lock:
        status["connected"] = False
    save_liquidations()
    print("Liquidation WebSocket disconnected; reconnecting", flush=True)

def liquidation_heartbeat_worker():
    """Persist connection liveness independently of rare liquidation events."""
    while True:
        with lock:
            if status["connected"]:
                status["heartbeat_at"] = utc()
        save_liquidations()
        time.sleep(30)


def liquidation_worker():
    while True:
        try:
            ws = websocket.WebSocketApp(URL, on_open=on_open, on_message=on_message,
                                        on_error=on_error, on_close=on_close)
            ws.run_forever(ping_interval=20, ping_timeout=10)
        except Exception as exc:
            on_error(None, exc)
        with lock:
            status["connected"] = False
        save_liquidations()
        time.sleep(5)

def dashboard_server():
    class Handler(SimpleHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/healthz":
                with lock:
                    connected = status["connected"]
                    last_message = status["last_message"]
                    last_error = status["last_error"]
                    market_ok = status["market_ok"]
                    market_updated_at = status["market_updated_at"]
                market_fresh = False
                if market_ok and market_updated_at:
                    try:
                        updated = datetime.fromisoformat(market_updated_at.replace("Z", "+00:00"))
                        market_fresh = (datetime.now(timezone.utc) - updated).total_seconds() <= 180
                    except (TypeError, ValueError):
                        market_fresh = False
                healthy = connected and market_fresh
                body = json.dumps({
                    "service": "BTC Signal Pro Elite live runner",
                    "process_alive": True,
                    "liquidation_websocket_connected": connected,
                    "market_collection_healthy": market_ok,
                    "market_snapshot_fresh_within_180s": market_fresh,
                    "market_updated_at": market_updated_at,
                    "continuous": healthy,
                    "last_message_at": last_message,
                    "last_error": last_error,
                    "checked_at": utc()
                }).encode("utf-8")
                self.send_response(200 if healthy else 503)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            return super().do_GET()

        def log_message(self, fmt, *args):
            print("HTTP:", fmt % args, flush=True)

    port = int(os.environ.get("PORT", "8080"))
    server = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    os.chdir(ROOT)
    print("Dashboard and /healthz listening on", port, flush=True)
    server.serve_forever()

def run_step(name, script, timeout=100):
    result = subprocess.run([sys.executable, str(ROOT / script)], cwd=ROOT,
                            timeout=timeout, capture_output=True, text=True)
    if result.stdout:
        print(name + " output:", result.stdout[-2500:], flush=True)
    if result.returncode:
        print(name + " failed:", (result.stderr or "unknown error")[-1500:], flush=True)
        return False
    print(name + " completed", flush=True)
    return True


def monitor_worker():
    while True:
        started = time.time()
        try:
            market_ok = run_step("Futures market collection", "market_data.py", timeout=100)
            with lock:
                status["market_ok"] = market_ok
                status["market_updated_at"] = utc() if market_ok else None
            if not market_ok:
                publish_wait_override(ROOT / "signal_result.json", "MARKET_DATA", "Latest Futures market collection failed; prior snapshots are stale.")
                print("Market collection failed; published signal forced to WAIT.", flush=True)
            else:
                news_ok = run_step("News/event risk scan", "news_guard.py", timeout=60)
                if not news_ok:
                    publish_wait_override(ROOT / "signal_result.json", "NEWS_SCAN", "News/event-risk scan failed; directional signals disabled.")
                else:
                    signal_ok = run_step("Signal confluence engine", "signal_engine.py", timeout=45)
                    if not signal_ok:
                        publish_wait_override(ROOT / "signal_result.json", "SIGNAL_ENGINE", "Signal engine failed; directional signals disabled.")
                    else:
                        run_step("Paper-trade journal (no orders)", "paper_trader.py", timeout=45)
                        run_step("Advanced metrics", "advanced_modules.py", timeout=60)
            run_step("Derivatives and news monitor", "bot/monitor.py", timeout=55)
        except subprocess.TimeoutExpired as exc:
            with lock:
                status["market_ok"] = False
                status["market_updated_at"] = None
            publish_wait_override(ROOT / "signal_result.json", "RUNNER_TIMEOUT", str(exc))
            print("Live scan timed out; signal forced to WAIT:", str(exc), flush=True)
        except Exception as exc:
            with lock:
                status["market_ok"] = False
                status["market_updated_at"] = None
            publish_wait_override(ROOT / "signal_result.json", "RUNNER_EXCEPTION", str(exc))
            print("Live monitor runner error; signal forced to WAIT:", str(exc), flush=True)
        elapsed = time.time() - started
        time.sleep(max(5, 60 - elapsed))

if __name__ == "__main__":
    threading.Thread(target=liquidation_worker, daemon=True).start()
    threading.Thread(target=liquidation_heartbeat_worker, daemon=True).start()
    threading.Thread(target=dashboard_server, daemon=True).start()
    monitor_worker()
