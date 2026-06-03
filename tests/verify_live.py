"""
Live endpoint verification script.
Executes each check, captures exact response, exits 0 only if ALL pass.
"""
import json
import sys
import uuid
import urllib.request
import urllib.error
from datetime import datetime, timedelta, timezone

BASE = "http://localhost:8000"
NOW = datetime.now(timezone.utc)
results = []


def ts(offset=0):
    return (NOW + timedelta(seconds=offset)).isoformat()


def uid():
    return str(uuid.uuid4())


def get(path):
    url = BASE + path
    with urllib.request.urlopen(url, timeout=10) as r:
        body = json.loads(r.read())
        return r.status, body


def post(path, data):
    url = BASE + path
    body = json.dumps(data).encode()
    req = urllib.request.Request(
        url, data=body, headers={"Content-Type": "application/json"}
    )
    with urllib.request.urlopen(req, timeout=10) as r:
        body = json.loads(r.read())
        return r.status, body


def record(name, status, http_code, response, passed):
    results.append({
        "check": name,
        "http_code": http_code,
        "passed": passed,
        "response_snippet": response,
    })
    mark = "PASS" if passed else "FAIL"
    print(f"\n[{mark}] {name}")
    print(f"  HTTP: {http_code}")
    snippet = json.dumps(response, indent=2)
    # Print first 20 lines of response
    lines = snippet.split("\n")[:20]
    for line in lines:
        print(f"  {line}")
    if len(snippet.split("\n")) > 20:
        print("  ... (truncated)")


# ── CHECK 1: app.main:app exists ────────────────────────────────────────────
print("=" * 60)
print("CHECK 1: app.main:app importable")
try:
    sys.path.insert(0, "c:/Users/saafi/OneDrive/Desktop/AI-powered Store Intelligence System/store-intelligence")
    from app.main import app as fastapi_app
    routes = [r.path for r in fastapi_app.routes if hasattr(r, "methods")]
    record("app.main:app exists", "import", "N/A",
           {"title": fastapi_app.title, "version": fastapi_app.version, "routes": routes},
           len(routes) >= 6)
except Exception as e:
    record("app.main:app exists", "import", "ERROR", {"error": str(e)}, False)

# ── CHECK 2: uvicorn /health ─────────────────────────────────────────────────
print("\n" + "=" * 60)
print("CHECK 2: GET /health")
try:
    code, body = get("/health")
    passed = (code == 200 and body.get("status") in ("healthy", "degraded", "unhealthy")
              and body.get("database", {}).get("status") == "connected")
    record("GET /health", "OK", code, body, passed)
except Exception as e:
    record("GET /health", "ERROR", "N/A", {"error": str(e)}, False)

# ── CHECK 3: /docs returns 200 ───────────────────────────────────────────────
print("\n" + "=" * 60)
print("CHECK 3: GET /docs")
try:
    url = BASE + "/docs"
    with urllib.request.urlopen(url, timeout=10) as r:
        code = r.status
        content_type = r.headers.get("content-type", "")
        html_preview = r.read(200).decode(errors="replace")
    passed = code == 200 and "text/html" in content_type
    record("GET /docs returns HTML", "OK", code,
           {"content_type": content_type, "html_preview": html_preview[:120]}, passed)
except Exception as e:
    record("GET /docs returns HTML", "ERROR", "N/A", {"error": str(e)}, False)

# ── CHECK 4: POST /events/ingest with real sample events ────────────────────
print("\n" + "=" * 60)
print("CHECK 4: POST /events/ingest")
v1 = "VIS_VERIFY_001"
batch = {
    "source": "test",
    "events": [
        {"event_id": uid(), "event_type": "ENTRY",
         "store_id": "ST1076", "camera_id": "CAM3",
         "visitor_id": v1, "timestamp": ts(-700),
         "is_staff": False, "confidence": 0.91, "session_seq": 1},
        {"event_id": uid(), "event_type": "ZONE_ENTER",
         "store_id": "ST1076", "camera_id": "CAM1",
         "visitor_id": v1, "timestamp": ts(-600),
         "zone_id": "PURPLLE_MUM_1076_Z01", "zone_name": "Left Shelf",
         "zone_type": "SHELF", "is_staff": False, "confidence": 0.90,
         "session_seq": 2, "dwell_ms": 0},
        {"event_id": uid(), "event_type": "ZONE_DWELL",
         "store_id": "ST1076", "camera_id": "CAM1",
         "visitor_id": v1, "timestamp": ts(-550),
         "zone_id": "PURPLLE_MUM_1076_Z01", "zone_name": "Left Shelf",
         "zone_type": "SHELF", "is_staff": False, "confidence": 0.87,
         "session_seq": 3, "dwell_ms": 30000},
        {"event_id": uid(), "event_type": "BILLING_QUEUE_JOIN",
         "store_id": "ST1076", "camera_id": "CAM5",
         "visitor_id": v1, "timestamp": ts(-300),
         "zone_id": "PURPLLE_MUM_1076_Z_BILLING_01",
         "zone_name": "Billing Counter Queue", "zone_type": "BILLING",
         "is_staff": False, "confidence": 0.85,
         "session_seq": 4, "dwell_ms": 0,
         "queue_depth": 2, "queue_position": 1},
        {"event_id": uid(), "event_type": "EXIT",
         "store_id": "ST1076", "camera_id": "CAM3",
         "visitor_id": v1, "timestamp": ts(-10),
         "is_staff": False, "confidence": 0.88, "session_seq": 5},
    ]
}
try:
    code, body = post("/events/ingest", batch)
    passed = (code == 200
              and body.get("accepted", 0) == 5
              and body.get("rejected", 0) == 0
              and "trace_id" in body)
    record("POST /events/ingest (5 events)", "OK", code, body, passed)
except Exception as e:
    record("POST /events/ingest (5 events)", "ERROR", "N/A", {"error": str(e)}, False)

# Idempotency check: send same batch again
try:
    code2, body2 = post("/events/ingest", batch)
    passed2 = (code2 == 200
               and body2.get("accepted", -1) == 0
               and body2.get("duplicates", 0) == 5)
    record("POST /events/ingest idempotency (re-send)", "OK", code2, body2, passed2)
except Exception as e:
    record("POST /events/ingest idempotency", "ERROR", "N/A", {"error": str(e)}, False)

# ── CHECK 5: GET /stores/ST1076/metrics ─────────────────────────────────────
print("\n" + "=" * 60)
print("CHECK 5: GET /stores/ST1076/metrics")
try:
    code, body = get("/stores/ST1076/metrics")
    passed = (code == 200
              and body.get("store_id") == "ST1076"
              and isinstance(body.get("unique_visitors"), int)
              and isinstance(body.get("conversion_rate"), float)
              and "trace_id" in body)
    record("GET /stores/ST1076/metrics", "OK", code, body, passed)
except Exception as e:
    record("GET /stores/ST1076/metrics", "ERROR", "N/A", {"error": str(e)}, False)

# ── CHECK 6: GET /stores/ST1076/funnel ──────────────────────────────────────
print("\n" + "=" * 60)
print("CHECK 6: GET /stores/ST1076/funnel")
try:
    code, body = get("/stores/ST1076/funnel")
    stages = body.get("funnel", [])
    stage_names = [s["stage"] for s in stages]
    counts = [s["count"] for s in stages]
    monotonic = all(counts[i] >= counts[i+1] for i in range(len(counts)-1))
    passed = (code == 200
              and stage_names == ["ENTRY", "ZONE_VISIT", "BILLING_QUEUE", "PURCHASE"]
              and monotonic
              and "trace_id" in body)
    record("GET /stores/ST1076/funnel", "OK", code, body, passed)
except Exception as e:
    record("GET /stores/ST1076/funnel", "ERROR", "N/A", {"error": str(e)}, False)

# ── CHECK 7: GET /stores/ST1076/heatmap ─────────────────────────────────────
print("\n" + "=" * 60)
print("CHECK 7: GET /stores/ST1076/heatmap")
try:
    code, body = get("/stores/ST1076/heatmap")
    zones = body.get("zones", [])
    scores_valid = all(0 <= z["visit_score"] <= 100 for z in zones)
    passed = (code == 200
              and body.get("store_id") == "ST1076"
              and isinstance(zones, list)
              and scores_valid
              and "normalisation_basis" in body
              and "trace_id" in body)
    record("GET /stores/ST1076/heatmap", "OK", code, body, passed)
except Exception as e:
    record("GET /stores/ST1076/heatmap", "ERROR", "N/A", {"error": str(e)}, False)

# ── CHECK 8: GET /stores/ST1076/anomalies ───────────────────────────────────
print("\n" + "=" * 60)
print("CHECK 8: GET /stores/ST1076/anomalies")
try:
    code, body = get("/stores/ST1076/anomalies")
    anomalies = body.get("anomalies", [])
    valid_severities = all(a["severity"] in ("INFO", "WARN", "CRITICAL")
                           for a in anomalies)
    valid_types = all(a["anomaly_type"] in (
        "BILLING_QUEUE_SPIKE", "CONVERSION_DROP", "DEAD_ZONE", "STALE_FEED")
                      for a in anomalies)
    passed = (code == 200
              and body.get("store_id") == "ST1076"
              and isinstance(body.get("active_count"), int)
              and body["active_count"] == len(anomalies)
              and valid_severities and valid_types
              and "trace_id" in body)
    record("GET /stores/ST1076/anomalies", "OK", code, body, passed)
except Exception as e:
    record("GET /stores/ST1076/anomalies", "ERROR", "N/A", {"error": str(e)}, False)

# ── CHECK 9: 404 on unknown store ────────────────────────────────────────────
print("\n" + "=" * 60)
print("CHECK 9: GET /stores/UNKNOWN_STORE/metrics (expect 404)")
try:
    get("/stores/UNKNOWN_STORE/metrics")
    record("Unknown store returns 404", "WRONG", 200, {"error": "should have been 404"}, False)
except urllib.error.HTTPError as e:
    body = json.loads(e.read())
    passed = e.code == 404
    record("Unknown store returns 404", "OK", e.code, body, passed)
except Exception as e:
    record("Unknown store returns 404", "ERROR", "N/A", {"error": str(e)}, False)

# ── SUMMARY ──────────────────────────────────────────────────────────────────
print("\n" + "=" * 60)
total = len(results)
passed_count = sum(1 for r in results if r["passed"])
failed_count = total - passed_count

print(f"\nSUMMARY: {passed_count}/{total} checks passed")
for r in results:
    mark = "PASS" if r["passed"] else "FAIL"
    print(f"  [{mark}] {r['check']} (HTTP {r['http_code']})")

if failed_count > 0:
    print(f"\n{failed_count} CHECKS FAILED")
    sys.exit(1)
else:
    print("\nALL CHECKS PASSED — SUBMISSION READY")
    sys.exit(0)
