import unittest
from unittest.mock import patch
import market_data


class ProviderSelectionTests(unittest.TestCase):
    def test_primary_collector_is_binance_five_coin_15m_pipeline(self):
        expected = {
            "symbol": "BTCUSDT", "market_type": "BINANCE_USDM_FUTURES",
            "data_quality": {"core_timeframes_ok": True, "futures_only": True,
                            "status": "HEALTHY", "warnings": []},
            "timeframes": {"15m": {"ok": True}, "4h": {"ok": True}, "1d": {"ok": True}},
            "symbols": {"BTCUSDT": {}, "ETHUSDT": {}, "BNBUSDT": {}, "SOLUSDT": {}, "XRPUSDT": {}}
        }
        with patch.object(market_data, "collect_binance", return_value=expected) as primary:
            result = market_data.collect()
        primary.assert_called_once_with()
        self.assertIs(result, expected)
        self.assertEqual(set(result["timeframes"]), {"15m", "4h", "1d"})
        self.assertEqual(set(result["symbols"]), {"BTCUSDT", "ETHUSDT", "BNBUSDT", "SOLUSDT", "XRPUSDT"})

    def test_collector_does_not_use_other_venue_fallbacks(self):
        with patch.object(market_data, "collect_binance", return_value={"ok": True}), \
             patch.object(market_data, "collect_bybit") as bybit, \
             patch.object(market_data, "collect_bitget") as bitget, \
             patch.object(market_data, "collect_okx") as okx:
            market_data.collect()
        bybit.assert_not_called()
        bitget.assert_not_called()
        okx.assert_not_called()


if __name__ == "__main__":
    unittest.main()
