#!/usr/bin/env python3
"""Cluster only liquidation prints actually observed in the sampled feed."""
import json
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

def build_report(payload, bucket_pct=0.15, min_events=2, min_notional=25000.0):
    events = payload.get("events", []) if isinstance(payload, dict) else []
    buckets = defaultdict(list)
    valid = []
    for e in events:
        try:
            side=str(e["side"]).upper()
            price=float(e["price"])
            notional=float(e["notional_usdt"])
            stamp=int(e.get("time",0))
            if side not in ("BUY","SELL") or price<=0 or notional<=0:
                continue
            valid.append((side,price,notional,stamp))
            key=(side, round(price/(price*bucket_pct/100.0)))
            buckets[key].append((price,notional,stamp))
        except (KeyError,TypeError,ValueError):
            continue
    clusters=[]
    for (side,_), rows in buckets.items():
        total=sum(x[1] for x in rows)
        if len(rows)<min_events or total<min_notional:
            continue
        clusters.append({
            "liquidation_side":"SHORTS" if side=="BUY" else "LONGS",
            "event_count":len(rows),"total_notional_usdt":round(total,2),
            "price_low":round(min(x[0] for x in rows),2),
            "price_high":round(max(x[0] for x in rows),2),
            "vwap_price":round(sum(x[0]*x[1] for x in rows)/total,2),
            "first_event_time":min(x[2] for x in rows),
            "last_event_time":max(x[2] for x in rows)})
    clusters.sort(key=lambda x:x["total_notional_usdt"],reverse=True)
    connected=bool(payload.get("connected"))
    return {
        "status":"OBSERVED_CLUSTERS" if clusters else ("NO_EVENTS_OBSERVED" if not valid and connected else "NO_QUALIFYING_CLUSTER" if connected else "DATA_UNAVAILABLE"),
        "source":payload.get("source","Unknown"),
        "generated_at":datetime.now(timezone.utc).isoformat(),
        "sample_window_seconds":payload.get("sample_window_seconds"),
        "continuous":False,"events_analyzed":len(valid),"clusters":clusters[:20],
        "method":{"price_bucket_width_pct":bucket_pct,"minimum_events":min_events,"minimum_cluster_notional_usdt":min_notional},
        "note":"Only sampled observed liquidation prints. No events does not mean no liquidation liquidity; this is not continuous coverage or a forecast."}

def main():
    try: payload=json.loads(Path("liquidation_data.json").read_text(encoding="utf-8"))
    except (OSError,ValueError): payload={"connected":False,"events":[]}
    report=build_report(payload)
    Path("liquidation_cluster_report.json").write_text(json.dumps(report,indent=2),encoding="utf-8")
    print(json.dumps({"status":report["status"],"events":report["events_analyzed"],"clusters":len(report["clusters"])},indent=2))

if __name__=="__main__": main()
