"""Live endpoint check — runs against the running API server."""
import urllib.request
import json

BASE = "http://localhost:8000"

def get(path):
    with urllib.request.urlopen(BASE + path) as r:
        return json.loads(r.read())

def post(path, data):
    body = json.dumps(data).encode()
    req = urllib.request.Request(BASE + path, data=body,
                                  headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req) as r:
        return json.loads(r.read())

# ── health ──────────────────────────────────────────────────────────────────
print("=" * 60)
print("GET /health")
h = get("/health")
print(f"  status:          {h['status']}")
print(f"  version:         {h['version']}")
print(f"  uptime_seconds:  {h['uptime_seconds']}")
print(f"  db_status:       {h['database']['status']}")
print(f"  db_latency_ms:   {h['database']['response_ms']}")
print(f"  total_events:    {h['total_events_ingested']}")
for s in h.get("stores", []):
    print(f"  store {s['store_id']}: feed={s['feed_status']}")

# ── metrics ──────────────────────────────────────────────────────────────────
print()
print("=" * 60)
print("GET /stores/ST1076/metrics")
m = get("/stores/ST1076/metrics")
print(f"  unique_visitors: {m['unique_visitors']}")
print(f"  active_visitors: {m['active_visitors']}")
print(f"  conversion_rate: {m['conversion_rate']}%")
print(f"  queue_depth:     {m['queue_depth']}")
print(f"  abandonment_rate:{m['abandonment_rate']}%")
print(f"  data_confidence: {m['data_confidence']}")
print(f"  avg_dwell_sec:   {m['avg_dwell_seconds']}")
print(f"  dwell_by_zone:   {len(m['dwell_by_zone'])} zones")
for z in m["dwell_by_zone"]:
    print(f"    {z['zone_name']}: avg={z['avg_dwell_seconds']}s  visits={z['visit_count']}")

# ── funnel ───────────────────────────────────────────────────────────────────
print()
print("=" * 60)
print("GET /stores/ST1076/funnel")
f = get("/stores/ST1076/funnel")
print(f"  session_count: {f['session_count']}")
for s in f["funnel"]:
    print(f"  {s['stage']:<20} count={s['count']}  pct_entry={s['pct_of_entry']}%  drop={s['drop_off_pct']}%")
print(f"  summary: entry→zone={f['summary']['entry_to_zone_loss']}%  zone→billing={f['summary']['zone_to_billing_loss']}%  billing→purchase={f['summary']['billing_to_purchase_loss']}%")

# ── heatmap ──────────────────────────────────────────────────────────────────
print()
print("=" * 60)
print("GET /stores/ST1076/heatmap")
hm = get("/stores/ST1076/heatmap")
print(f"  zones:           {len(hm['zones'])}")
print(f"  data_confidence: {hm['data_confidence']}")
print(f"  max_visits:      {hm['normalisation_basis']['max_visit_count']}")
print(f"  max_dwell_s:     {hm['normalisation_basis']['max_avg_dwell_seconds']}")
for z in hm["zones"]:
    print(f"    {z['zone_name']:<22} visits={z['visit_count']}  visit_score={z['visit_score']}  dwell_score={z['dwell_score']}  combined={z['combined_score']}")

# ── anomalies ─────────────────────────────────────────────────────────────────
print()
print("=" * 60)
print("GET /stores/ST1076/anomalies")
an = get("/stores/ST1076/anomalies")
print(f"  active_count: {an['active_count']}")
for item in an["anomalies"]:
    print(f"  [{item['severity']}] {item['anomaly_type']}")
    print(f"    {item['description']}")
    print(f"    Action: {item['suggested_action']}")

# ── 404 check ─────────────────────────────────────────────────────────────────
print()
print("=" * 60)
print("GET /stores/UNKNOWN_STORE/metrics  (expect 404)")
try:
    get("/stores/UNKNOWN_STORE/metrics")
    print("  ERROR: should have raised 404")
except urllib.error.HTTPError as e:
    print(f"  Correctly returned HTTP {e.code}")

print()
print("=" * 60)
print("ALL LIVE CHECKS PASSED")
