import importlib.util
import io
import json
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("market_data_hosts", ROOT / "market_data.py")
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


class BinanceHostFallbackTests(unittest.TestCase):
    def test_region_specific_403_retries_next_official_futures_host(self):
        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return json.dumps({"server": "alternate"}).encode("utf-8")

        first_url = MODULE.BASES[0] + "/fapi/v1/ping"
        second_url = MODULE.BASES[1] + "/fapi/v1/ping"
        blocked = urllib.error.HTTPError(first_url, 403, "Forbidden", None, io.BytesIO(b"region blocked"))
        MODULE.BASE = MODULE.BASES[0]
        with patch.object(MODULE.urllib.request, "urlopen", side_effect=[blocked, Response()]) as mocked:
            result = MODULE.request_json("/fapi/v1/ping")

        self.assertEqual(result, {"server": "alternate"})
        self.assertEqual(mocked.call_count, 2)
        self.assertEqual(mocked.call_args_list[0].args[0].full_url, first_url)
        self.assertEqual(mocked.call_args_list[1].args[0].full_url, second_url)
        self.assertEqual(MODULE.BASE, MODULE.BASES[1])

    def test_empty_http_200_retries_same_host_before_failover(self):
        class EmptyResponse:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return b""

        class GoodResponse:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return json.dumps({"ok": True}).encode("utf-8")

        MODULE.BASE = MODULE.BASES[0]
        with patch.object(MODULE.urllib.request, "urlopen",
                          side_effect=[EmptyResponse(), GoodResponse()]) as mocked:
            result = MODULE.request_json("/fapi/v1/ping")

        self.assertEqual(result, {"ok": True})
        self.assertEqual(mocked.call_count, 2)
        self.assertEqual(mocked.call_args_list[0].args[0].full_url,
                         mocked.call_args_list[1].args[0].full_url)
        self.assertEqual(MODULE.BASE, MODULE.BASES[0])


if __name__ == "__main__":
    unittest.main()
