import importlib.util
import unittest
from pathlib import Path
from unittest.mock import patch

P = Path(__file__).resolve().parents[1] / "multi_market_scanner.py"
S = importlib.util.spec_from_file_location("multi_market_scanner", P)
M = importlib.util.module_from_spec(S)
S.loader.exec_module(M)


class MultiMarketScannerTests(unittest.TestCase):
    def test_scans_all_eligible_pairs_but_samples_flow_by_volume(self):
        symbols = {f"COIN{i}USDT": float(i + 1) for i in range(120)}
        flow_symbols = []

        def analyze(market, symbol, quote_volume):
            return {"market": market, "symbol": symbol, "quote_volume_24h": quote_volume,
                    "direction": "LONG" if int(symbol[4:-4]) % 2 else "WAIT"}

        def flow(market, symbol):
            flow_symbols.append(symbol)
            return {"status": "OBSERVED_LARGE_TRADE_PROXY"}

        with patch.object(M, "discover", return_value=(150, 1_000_000.0, symbols)), \
             patch.object(M, "analyze_symbol", side_effect=analyze), \
             patch.object(M, "analyze_large_trade_flow", side_effect=flow):
            result = M.scan_market("SPOT")

        self.assertEqual(result["analyzed"], 120)
        self.assertEqual(result["large_trade_flow_sampled"], 100)
        self.assertEqual(len(flow_symbols), 100)
        self.assertEqual(set(flow_symbols), {f"COIN{i}USDT" for i in range(20, 120)})
        not_sampled = [x for x in result["results"] if x["large_trade_flow"]["status"] == "NOT_SAMPLED"]
        self.assertEqual(len(not_sampled), 20)


if __name__ == "__main__":
    unittest.main()
