# BTC Signal Pro Elite

Phone-friendly BTC/USDT signal dashboard. It is **signal-only**: it does not connect to your Binance account, place orders, or require exchange API keys.

## Open the dashboard
GitHub Pages: https://arslanjaved22244-gif.github.io/btc-signal-pro-elite/

## Install on iPhone (free)
1. Open the GitHub Pages link above in **Safari** on your iPhone.
2. Tap the **Share** button (square with an up arrow).
3. Choose **Add to Home Screen**.
4. Keep the suggested name **BTC Signal** and tap **Add**.
5. Open the new BTC Signal icon from your Home Screen.

This is an installable web app (PWA), not an App Store listing. The app shell can open offline, but live prices, market snapshots and AI forecasts still require an internet connection. iOS may keep some browser chrome or apply platform-specific install behavior.

## What is included
- Multi-timeframe BTC context: 5m, 15m, 1h, 4h and 1d.
- Experimental ML forecasts for 15m, 30m, 1h and 4h, including a Random Forest, gradient-boosting, neural MLP and optional XGBoost ensemble.
- Chronological holdout validation and conservative WAIT gates. Model scores are not calibrated win probabilities and are not guarantees of future performance.
- Public derivatives monitor: funding, open interest where available, executed taker-flow feed where published, rolling CVD proxy, order-book imbalance and large-trade size alerts.
- Data-health audit for 5m candles, five-timeframe coverage, funding, OI, taker flow, CVD, order book, news freshness, Trump-post archive availability, cross-exchange perpetual comparison and liquidation monitoring. The GitHub Actions liquidation collector samples the Binance force-order WebSocket for 10 seconds per scheduled run (about every 15 minutes); it is not continuous and misses events between samples. A genuinely continuous WebSocket requires the separate always-on `live_runner.py` host. Missing/stale feeds are shown as unavailable, not guessed.
- Market-risk headline scanning plus an independent archive RSS of public @realDonaldTrump Truth Social posts (`trumpstruth.org/feed`). Relevant posts/headlines trigger at least a 30-minute WAIT lock. The archive is third-party, not an official Truth Social API; it may lag or omit deleted/visual-only content.
- Dashboard BTC price refreshes in the open browser every 5 seconds. This is client-side price refresh only; it is not a 5-second AI retraining or server-side signal cycle.
- Full dashboard indicators refresh every 30 seconds, while the published server-side AI output follows GitHub Actions on a best-effort 15-minute market-data schedule (AI retraining runs separately) and can be delayed.

## Important limitations
- Derivatives data uses public perpetual-Futures exchange endpoints with provider fallback (Binance, Bybit, Bitget and OKX where reachable); the selected venue can vary by runner-region access and field availability. Verify the displayed source and compare with Binance execution price/liquidity.
- Large trades are size alerts, not verified whale identities.
- CVD is an estimate from recent public trades, not exchange-wide consolidated order flow.
- Experimental AI forecasts may return WAIT frequently when validation quality is weak. That is intentional.
- Max leverage guidance is 10x only as a ceiling, not a recommendation. Leverage magnifies losses; fees, funding, slippage and liquidation can make outcomes worse.
- No model accuracy or profit is guaranteed. Review all signals manually and use independent risk controls.

## Alerts
Telegram integration is intentionally not part of this setup. The dashboard remains signal-only and does not require bot tokens, exchange API keys, or paid alert services.

## 24/7 hosting
`live_runner.py` provides a persistent liquidation WebSocket and a periodic monitor, but it must run on an always-on host. See `DEPLOY_VPS.md`. GitHub Actions schedules are best-effort and do not provide a guaranteed 5-second backend. The current live runner polls the REST/news monitor about once per minute to avoid excessive public API requests; the dashboard price itself refreshes every 5 seconds in an open browser. The dashboard distinguishes short GitHub Actions samples from a genuinely connected, recently active continuous liquidation stream when `live_runner.py` is hosted.

## Automation
GitHub Actions publishes the public market snapshot on a best-effort 15-minute schedule; AI training runs separately. These schedules can be delayed. You can inspect run history in the repository's **Actions** tab.


## Institutional Intelligence (v6 layer)

Open the additional [Institutional Intelligence dashboard](./institutional.html) for:
- Market regime classification (bull trend, bear trend, range/chop, transition, high volatility).
- Estimated 15m candle-volume profile, POC, 70% value area and VWAP.
- Recent 15m liquidity sweep / breakout and false-breakout context.
- Public Deribit BTC options snapshot (put/call open interest, volume, implied volatility and approximate max pain).
- 14-day hourly BTC return correlations with Nasdaq, DXY and Gold (where public feeds are available).
- 15m, 30m and 1h research-only next-move scenarios.
- A strict signal-quality gate.

The quality gate blocks LONG/SHORT until all checks pass: the AI model beats the majority-class baseline, macro-F1 is at least 30, at least 30 shadow forecasts are closed and pass validation, and a cost-aware 300+ candle holdout backtest is completed with positive net return. This is deliberately conservative and may keep the system on WAIT for an extended period. Options and macro feeds are optional context and are marked unavailable if a public source fails.

This layer is public-data research only. It does not place orders, and scenario scores are not calibrated probabilities or profit guarantees. GitHub Actions refreshes market and signal snapshots on a best-effort 15-minute schedule, subject to delays; AI training runs separately. It is not a five-second server-side AI engine.


## Free operation mode (no VPS)

The project can be used without a paid server:
1. Keep the GitHub Pages dashboard enabled and open the published URL.
2. Keep the existing GitHub Actions scheduled workflows enabled; they publish best-effort market and signal snapshots using GitHub-hosted runners.
3. Check the repository Actions tab for failed or delayed runs. GitHub-hosted schedules are not guaranteed to run exactly on time.
4. Do not configure `live_runner.py` or purchase a VPS for this free mode.

**Free-mode limitations:** GitHub Actions can only sample the liquidation WebSocket during each job; it cannot maintain a continuous WebSocket between jobs. Therefore continuous liquidation-feed health must remain PARTIAL/UNAVAILABLE in free mode. The browser's five-second price refresh works only while the dashboard is open and does not mean the backend AI is recalculated every five seconds. If public exchange APIs are blocked by the runner region (for example HTTP 403/451), the affected source must be shown unavailable and the bot must use a verified fallback or WAIT; never invent or silently reuse stale data.

The AI quality gate must not be weakened to make the dashboard show LONG/SHORT. Until the model beats its majority baseline, meets the macro-F1 threshold, closes enough shadow forecasts, and produces a positive cost-aware holdout backtest, WAIT is the correct safe output. Free hosting does not change those validation requirements.


## Current independent strategy validation (2026-11-28)

The latest completed real Futures candle evaluation finished successfully as a workflow, but the strategy did **not** pass profitability validation. The evaluation used 17,999 5m, 5,999 15m, 1,499 1h and 599 4h OKX BTC-USDT-SWAP perpetual candles. The data-health audit was HEALTHY, but the three predeclared families all had negative calibration net expectancy after the configured 0.14% round-trip cost: breakout -0.16158% (33 trades), mean reversion -0.15769% (49 trades), and trend pullback -0.14515% (42 trades). No family was eligible, so the untouched OOS stage was not used to select a strategy and the only authorized output is **WAIT**.

A successful GitHub Actions run means the evaluation completed; it does not mean a strategy is profitable. The OKX perpetual is a separate exchange reference, not Binance execution data. Funding over each simulated holding period, variable slippage, partial fills and liquidation effects are not fully modeled by this independent rule-strategy test. Do not enable directional signals or weaken gates based on this report. Re-run the evaluation on fresh data after a documented strategy change and retain a new untouched chronological holdout.

