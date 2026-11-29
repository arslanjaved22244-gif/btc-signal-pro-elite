import unittest

from triple_barrier_meta import build_dataset, purged_time_splits, triple_barrier_label


class TripleBarrierTests(unittest.TestCase):
    def setUp(self):
        self.candles = [
            {"high": 100, "low": 99, "close": 100},
            {"high": 103, "low": 99, "close": 102},
            {"high": 106, "low": 101, "close": 105},
            {"high": 105, "low": 100, "close": 104},
            {"high": 104, "low": 99, "close": 101},
        ]

    def test_long_target_first(self):
        out = triple_barrier_label(self.candles, {
            "signal_index": 0, "side": 1, "entry_price": 100, "atr": 2
        }, horizon=3, stop_atr=1, target_atr=2)
        self.assertEqual(out["barrier"], "TARGET")
        self.assertEqual(out["label"], 1)

    def test_same_bar_stop_target_is_stop_first(self):
        candles = [{"high": 100, "low": 100, "close": 100},
                   {"high": 105, "low": 97, "close": 101}]
        out = triple_barrier_label(candles, {
            "signal_index": 0, "side": 1, "entry_price": 100, "atr": 2
        }, horizon=1, stop_atr=1, target_atr=2)
        self.assertEqual(out["barrier"], "STOP")
        self.assertEqual(out["label"], 0)

    def test_short_stop(self):
        candles = [{"high": 100, "low": 100, "close": 100},
                   {"high": 103, "low": 96, "close": 98}]
        out = triple_barrier_label(candles, {
            "signal_index": 0, "side": -1, "entry_price": 100, "atr": 2
        }, horizon=1, stop_atr=1, target_atr=2)
        self.assertEqual(out["barrier"], "STOP")

    def test_features_preserved_and_costs_applied_to_timeout(self):
        rows = build_dataset(self.candles, [{
            "signal_index": 2, "side": 1, "entry_price": 105, "atr": 2,
            "features": {"rsi": 52, "cvd_delta": 1.2}
        }], horizon=2, stop_atr=10, target_atr=10, round_trip_cost_bps=100)
        self.assertEqual(rows[0]["features"]["rsi"], 52)
        self.assertIn("net_return_pct", rows[0])

    def test_purged_splits_do_not_leak_labels(self):
        rows = [{"signal_index": i * 10, "exit_index": i * 10 + 2,
                 "label": i % 2, "features": {"x": float(i)}} for i in range(18)]
        splits = purged_time_splits(rows, n_splits=3, embargo_bars=5)
        self.assertTrue(splits)
        for split in splits:
            cutoff = split["test"][0]["signal_index"] - 5
            self.assertTrue(all(r["exit_index"] < cutoff for r in split["train"]))


if __name__ == "__main__":
    unittest.main()
