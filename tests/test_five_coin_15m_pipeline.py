import importlib.util
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("btc_market_data_15m", ROOT / "market_data.py")
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


class FiveCoin15mPipelineTests(unittest.TestCase):
    def candle(self, stamp, index):
        return {
            "time": stamp, "open": 100 + index, "high": 102 + index,
            "low": 99 + index, "close": 101 + index, "volume": 2.0,
            "quote_volume": 200.0, "trades": 10,
            "taker_buy_base": 1.0, "taker_buy_quote": 100.0
        }

    def test_archive_fallback_retries_all_symbols_to_same_previous_utc_day(self):
        from datetime import datetime, timezone
        from unittest.mock import patch

        class FixedDateTime(datetime):
            @classmethod
            def now(cls, tz=None):
                return cls(2026, 11, 30, 14, 50, tzinfo=timezone.utc)

        calls = []
        def fake_history(symbol, start_ms, end_ms):
            calls.append((symbol, end_ms))
            full_end = int(datetime(2026, 11, 30, 14, 45, tzinfo=timezone.utc).timestamp() * 1000)
            if end_ms == full_end:
                raise RuntimeError("REST blocked; current-day archive not published")
            return {
                "symbol": symbol,
                "market_type": "USDT_PERPETUAL_FUTURES",
                "exchange": "BINANCE",
                "candle_source": "BINANCE_VISION_OFFICIAL_USDM_ARCHIVE",
                "timeframes": {
                    "15m": {"ok": True, "age_seconds": 90000, "candles": []},
                    "4h": {"ok": True, "age_seconds": 90000, "candles": []},
                    "1d": {"ok": True, "age_seconds": 90000, "candles": []}
                },
                "counts": {"15m": 100, "4h": 25, "1d": 4}
            }

        with (
            patch.object(MODULE, "datetime", FixedDateTime),
            patch.object(MODULE, "_collect_symbol_history", side_effect=fake_history),
            patch.object(MODULE, "safe_fetch", return_value={"ok": False, "data": None}),
        ):
            result = MODULE.collect()

        self.assertEqual(set(result["symbols"]), set(MODULE.SYMBOLS))
        self.assertTrue(result["data_quality"]["history_coverage_ok"])
        self.assertEqual(result["data_quality"]["status"], "DEGRADED")
        self.assertTrue(any("previous UTC midnight" in x
                            for x in result["data_quality"]["warnings"]))
        full_end = int(datetime(2026, 11, 30, 14, 45, tzinfo=timezone.utc).timestamp() * 1000)
        fallback_calls = [(symbol, end) for symbol, end in calls if end != full_end]
        fallback_ends = {end for _, end in fallback_calls}
        self.assertEqual(len(fallback_ends), 1)
        self.assertEqual({symbol for symbol, _ in fallback_calls}, set(MODULE.SYMBOLS))

    def test_bybit_linear_15m_fallback_normalizes_native_candles(self):
        from unittest.mock import patch

        start = 1_704_067_200_000
        rows = [[str(start + i * MODULE.FIFTEEN_MINUTES_MS), "100", "102", "99", "101", "12", "1200"] for i in range(2)]
        with patch.object(MODULE, "_bybit_json", return_value=list(reversed(rows))):
            result = MODULE._historical_15m_bybit("BTCUSDT", start, start + 2 * MODULE.FIFTEEN_MINUTES_MS)
        self.assertEqual([row["time"] for row in result], [start, start + MODULE.FIFTEEN_MINUTES_MS])
        self.assertEqual(result[0]["close"], 101.0)
        self.assertEqual(result[0]["quote_volume"], 1200.0)
        self.assertIsNone(result[0]["taker_buy_base"])

    def test_gateio_usdt_perpetual_15m_fallback_normalizes_candles(self):
        from unittest.mock import patch

        start = 1_704_067_200_000
        row = {"t": str(start // 1000), "o": "100", "h": "102", "l": "99", "c": "101", "v": "12", "sum": "1212"}
        with patch.object(MODULE, "_gate_json", return_value=[row]):
            result = MODULE._historical_15m_gate("BTCUSDT", start, start + MODULE.FIFTEEN_MINUTES_MS)
        self.assertEqual(result[0]["time"], start)
        self.assertEqual(result[0]["quote_volume"], 1212.0)
        self.assertEqual(result[0]["volume"], 12.0)
        self.assertIsNone(result[0]["taker_buy_base"])

    def test_gateio_request_uses_time_bounds_without_conflicting_limit(self):
        from unittest.mock import patch

        start = 1_704_067_200_000
        row = {"t": str(start // 1000), "o": "100", "h": "102", "l": "99", "c": "101", "v": "12", "sum": "1212"}
        with patch.object(MODULE, "_gate_json", return_value=[row]) as mocked:
            MODULE._historical_15m_gate("BTCUSDT", start, start + MODULE.FIFTEEN_MINUTES_MS)
        self.assertNotIn("from", mocked.call_args.args[1])
        self.assertIn("to", mocked.call_args.args[1])
        self.assertNotIn("limit", mocked.call_args.args[1])

    def test_okx_linear_swap_fallback_normalizes_closed_15m_candles(self):
        from unittest.mock import patch

        start = 1_704_067_200_000
        row = [str(start), "100", "102", "99", "101", "12", "12", "1212", "1"]
        with patch.object(MODULE, "_okx_json", return_value=[row]):
            result = MODULE._historical_15m_okx("BTCUSDT", start, start + MODULE.FIFTEEN_MINUTES_MS)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["time"], start)
        self.assertEqual(result[0]["close"], 101.0)
        self.assertEqual(result[0]["quote_volume"], 1212.0)
        self.assertIsNone(result[0]["taker_buy_base"])

    def test_strategy_timeframes_exclude_5m_and_1h(self):
        self.assertEqual(MODULE.TIMEFRAMES, ("15m", "4h", "1d"))
        self.assertEqual(MODULE.SYMBOL, "BTCUSDT")

    def test_four_hour_aggregation_requires_16_complete_utc_aligned_15m_candles(self):
        start = 1_704_067_200_000  # UTC midnight, divisible by four hours
        rows = [self.candle(start + i * 900_000, i) for i in range(16)]
        result = MODULE._aggregate_utc_15m(rows, 16, "4h")
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["source_candles"], 16)
        self.assertEqual(result[0]["open"], rows[0]["open"])
        self.assertEqual(result[0]["close"], rows[-1]["close"])
        self.assertEqual(result[0]["high"], max(x["high"] for x in rows))
        self.assertEqual(result[0]["low"], min(x["low"] for x in rows))

    def test_daily_aggregation_requires_96_complete_utc_aligned_15m_candles(self):
        start = 1_704_067_200_000
        rows = [self.candle(start + i * 900_000, i) for i in range(96)]
        result = MODULE._aggregate_utc_15m(rows, 96, "1d")
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["source_candles"], 96)
        self.assertEqual(result[0]["timeframe"], "1d")

    def test_partial_aggregation_group_is_discarded(self):
        start = 1_704_067_200_000
        rows = [self.candle(start + i * 900_000, i) for i in range(15)]
        self.assertEqual(MODULE._aggregate_utc_15m(rows, 16, "4h"), [])

    def test_gap_in_native_15m_data_discards_aggregate(self):
        start = 1_704_067_200_000
        rows = [self.candle(start + i * 900_000, i) for i in range(16)]
        rows[7]["time"] += 900_000
        self.assertEqual(MODULE._aggregate_utc_15m(rows, 16, "4h"), [])


if __name__ == "__main__":
    unittest.main()
