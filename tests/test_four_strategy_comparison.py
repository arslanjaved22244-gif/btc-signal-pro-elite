import math
import pytest

from research_stack.four_strategy_comparison import (
    STRATEGIES, ema, rsi, macd, metrics, resample, run_research, validate,
)


def candles(n=600, step=300_000):
    rows = []
    price = 50000.0
    for i in range(n):
        # Deterministic oscillation with a mild drift; tests mechanics, not profitability.
        price *= 1 + 0.00015 + 0.002 * math.sin(i / 9.0)
        rows.append({"time": i * step, "open": price * .999,
                     "high": price * 1.002, "low": price * .998,
                     "close": price, "volume": 100 + i % 13})
    return rows


def test_indicators_have_expected_shapes_and_warmup():
    values = [100 + i for i in range(80)]
    assert len(ema(values, 20)) == len(values)
    assert rsi(values, 14)[13] is None
    assert rsi(values, 14)[14] == 100
    line, signal = macd(values)
    assert len(line) == len(signal) == len(values)


def test_validation_rejects_bad_or_unordered_candles():
    with pytest.raises(ValueError):
        validate(candles(599))
    bad = candles()
    bad[10]["time"] = bad[9]["time"]
    with pytest.raises(ValueError):
        validate(bad)
    bad = candles()
    bad[10]["high"] = 1
    with pytest.raises(ValueError):
        validate(bad)


def test_resampling_only_keeps_complete_buckets():
    source = candles(600)
    result = resample(source, "15m")
    assert len(result) == 200
    assert result[0]["time"] == 0
    assert result[0]["volume"] == sum(x["volume"] for x in source[:3])


def test_metrics_report_costed_trade_statistics():
    result = metrics([{"net_return_pct": 1}, {"net_return_pct": -0.5}])
    assert result["trades"] == 2
    assert result["win_rate_pct"] == 50
    assert result["avg_net_return_pct"] == 0.25
    assert result["profit_factor"] == 2


def test_research_report_cannot_authorize_live_signals():
    report = run_research(candles(600))
    assert report["authorization"] == "NO_LIVE_SIGNAL_NO_ORDERS"
    assert report["status"] == "RESEARCH_ONLY_NOT_VALIDATED"
    assert set(report["timeframes"]["5m"]["strategies"]) == set(STRATEGIES)
    for strategy in STRATEGIES:
        item = report["timeframes"]["5m"]["strategies"][strategy]
        assert len(item["folds"]) == 3
        assert set(item["by_direction"]) == {"LONG", "SHORT"}
        assert item["status"] in {"PASS_RESEARCH_ONLY", "FAIL_RESEARCH_GATE"}
    assert report["timeframes"]["15m"]["status"] == "INSUFFICIENT_DATA"


def test_negative_cost_assumptions_are_rejected():
    with pytest.raises(ValueError):
        run_research(candles(), fee_bps=-1)
