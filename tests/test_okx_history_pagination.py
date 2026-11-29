import unittest
from unittest.mock import patch

import market_data


def candle_row(timestamp):
    return [
        str(timestamp), "60000", "60100", "59900", "60050",
        "12.5", "750000", "740000", "1"
    ]


class OkxHistoryPaginationTests(unittest.TestCase):
    @patch.object(market_data, "okx_request")
    def test_five_minute_history_fetches_multiple_pages(self, request):
        # Each response represents one older page of 300 completed candles.
        def page(_path, params):
            page_number = request.call_count - 1
            newest = 1_800_000_000_000 - page_number * 300 * 300_000
            return [
                candle_row(newest - index * 300_000)
                for index in range(300)
            ]

        request.side_effect = page
        rows = market_data.okx_candles("5m")

        self.assertEqual(request.call_count, 30)
        self.assertEqual(len(rows), 9000)
        self.assertEqual(rows, sorted(rows, key=lambda item: item["time"]))
        self.assertIn("after", request.call_args_list[1].args[1])

    @patch.object(market_data, "okx_request")
    def test_higher_timeframes_keep_single_page(self, request):
        newest = 1_800_000_000_000
        request.return_value = [
            candle_row(newest - index * 900_000)
            for index in range(300)
        ]

        rows = market_data.okx_candles("15m")

        self.assertEqual(request.call_count, 1)
        self.assertEqual(len(rows), 300)


    def test_taker_volume_aligns_only_exact_matching_candles(self):
        candles = [
            {"time": 1800000000000, "close": 60000, "volume": 2, "quote_volume": 120000},
            {"time": 1800000300000, "close": 60000, "volume": 1, "quote_volume": 60000},
            {"time": 1800000600000, "close": 60000, "volume": 1, "quote_volume": 60000},
        ]
        points = [
            {"timestamp": "1800000000000", "buyVol": "3", "sellVol": "1"},
            {"timestamp": "1800000300001", "buyVol": "1", "sellVol": "1"},
            {"timestamp": "1800000600000", "buyVol": "0", "sellVol": "2"},
        ]
        result = market_data.align_taker_flow_to_candles(candles, points)
        self.assertEqual(result["matched_candles"], 2)
        self.assertEqual(result["coverage_pct"], 66.67)
        self.assertAlmostEqual(candles[0]["taker_buy_quote"], 90000)
        self.assertNotIn("taker_buy_quote", candles[1])
        self.assertEqual(candles[2]["taker_buy_quote"], 0)


if __name__ == "__main__":
    unittest.main()
