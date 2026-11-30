# BTC Signal Pro Elite

Phone-friendly BTC/USDT signal dashboard. It is **signal-only**: it does not connect to your Binance account, place orders, or require exchange API keys.

## Strategy candle contract

The strategy and model inputs are restricted to these three timeframes:

- **15m:** native Binance USD-M Futures candles.
- **4H:** UTC aggregation from exactly 16 complete 15m candles.
- **1D:** UTC aggregation from exactly 96 complete 15m candles.

The five-symbol history set is BTCUSDT, ETHUSDT, BNBUSDT, SOLUSDT and XRPUSDT. Partial aggregation groups, missing intervals and incomplete candles are excluded. No 5m or 1h candles are used as strategy/model inputs.

## Migration status

The previous legacy AI model source, trained weights, inference path and 5m-based research components have been removed from the active repository. No 5m candle data is fetched, stored, trained on or used as strategy/model input. Directional ML confirmation remains disabled until a replacement is independently trained and validated on the exact 15m / UTC 4H / UTC 1D schema.

GitHub-hosted runners receive HTTP 451 from Binance Futures REST in the runner region. Historical candles can be retrieved from Binance's official USD-M public archive, but archive-only data is not live-fresh. Such snapshots are marked **DEGRADED**; signal and paper-trading gates remain **WAIT** until live-fresh data and required validation are available. Historical coverage is not proof of profitability.

## Open the dashboard

GitHub Pages: https://arslanjaved22244-gif.github.io/btc-signal-pro-elite/

## Install on iPhone (free)

1. Open the GitHub Pages link above in Safari on your iPhone.
2. Tap the Share button.
3. Choose **Add to Home Screen**.
4. Keep the suggested name **BTC Signal** and tap **Add**.
5. Open the new BTC Signal icon from your Home Screen.

This is an installable web app (PWA), not an App Store listing. The app shell can open offline, but live prices and current market feeds require an internet connection.

## Dashboard features

- 15m / UTC 4H / UTC 1D trend and indicator context.
- Public derivatives monitor: funding, open interest, taker-flow feeds, rolling CVD proxy, order-book imbalance and large-trade size alerts, where the public source is reachable.
- News and event-risk monitoring with conservative WAIT locks.
- Liquidity-sweep and false-breakout context.
- Five-coin historical candle coverage and a separate broader-market research scanner.
- Manual-only risk references. No exchange account connection, API keys or automated orders.

Rolling 1m/5m/15m labels, where shown for trade counts or liquidation counts, refer to elapsed-time sampling windows—not candle timeframes or strategy inputs.

## Research and safety limitations

- Large trades are size alerts, not verified whale identities.
- CVD is an estimate from recent public trades, not exchange-wide consolidated order flow.
- Public data providers may be unavailable or delayed. Missing/stale feeds are shown as unavailable, not guessed.
- Experimental scores are not calibrated win probabilities and are not guarantees of future performance.
- Maximum leverage guidance of 10x is a ceiling, not a recommendation. Leverage magnifies losses; fees, funding, slippage and liquidation can make outcomes worse.
- No model accuracy or profit is guaranteed. Review all signals manually and use independent risk controls.

## Alerts and hosting

Telegram integration is intentionally not part of this setup. GitHub Actions schedules are best-effort and do not provide guaranteed real-time processing. `live_runner.py` provides a persistent liquidation WebSocket and periodic monitor only when hosted on an always-on machine; it is not required for the dashboard to open.

## Validation

Run the complete unit-test suite with:

```bash
python -m unittest discover -s tests -v
```

A passing unit-test suite validates code behavior, not trading profitability. Profitability requires chronological out-of-sample testing with realistic fees, spread, slippage, funding and sufficient trade counts.
