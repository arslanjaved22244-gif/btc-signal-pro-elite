import unittest
from liquidation_cluster_analyzer import build_report

class ClusterTests(unittest.TestCase):
    def test_observed_clusters_are_grouped(self):
        p={"connected":True,"sample_window_seconds":60,"events":[
          {"side":"SELL","price":60000,"notional_usdt":60000,"time":1},
          {"side":"SELL","price":60020,"notional_usdt":60020,"time":2}]}
        r=build_report(p)
        self.assertEqual(r["status"],"OBSERVED_CLUSTERS")
        self.assertEqual(r["clusters"][0]["liquidation_side"],"LONGS")
    def test_no_events_not_misreported_as_no_liquidity(self):
        r=build_report({"connected":True,"events":[],"sample_window_seconds":10})
        self.assertEqual(r["status"],"NO_EVENTS_OBSERVED")
        self.assertIn("does not mean no liquidation liquidity",r["note"])
    def test_bad_events_ignored(self):
        r=build_report({"connected":True,"events":[{"side":"?", "price":0}]})
        self.assertEqual(r["events_analyzed"],0)

if __name__=="__main__": unittest.main()
