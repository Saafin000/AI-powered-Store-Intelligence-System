# RUN_RESULTS.md — Submission Readiness Verification

**Verified:** 2026-06-03  
**Method:** Automated live HTTP tests against running server — no assumptions, actual responses only  
**Script:** `tests/verify_live.py`  
**Result:** ✅ 10/10 checks PASSED

---

## Startup Command (exact)

```
# Must be run from inside the store-intelligence/ directory:
cd "c:\Users\saafi\OneDrive\Desktop\AI-powered Store Intelligence System\store-intelligence"
python -m uvicorn app.main:app --host 0.0.0.0 --port 8000
```

**Common error if run from wrong directory:**
```
ModuleNotFoundError: No module named 'app'
```
Fix: `cd` into `store-intelligence/` first, then run the command.

---

## Check 1 — app.main:app exists

**Command:** `python -c "from app.main import app; print(app.title)"`  
**Result:** PASS

```json
{
  "title": "Store Intelligence API",
  "version": "1.0.0",
  "routes": [
    "/openapi.json",
    "/docs",
    "/docs/oauth2-redirect",
    "/redoc",
    "/events/ingest",
    "/stores/{store_id}/metrics",
    "/stores/{store_id}/funnel",
    "/stores/{store_id}/heatmap",
    "/stores/{store_id}/anomalies",
    "/health"
  ]
}
```

All 6 application routes registered correctly.

---

## Check 2 — GET /health

**URL:** `http://localhost:8000/health`  
**HTTP Status:** 200  
**Result:** PASS

```json
{
  "status": "degraded",
  "timestamp": "2026-06-03T12:56:18.902667+00:00",
  "version": "1.0.0",
  "uptime_seconds": 396,
  "database": {
    "status": "connected",
    "response_ms": 0.0,
    "error": null
  },
  "stores": [
    {
      "store_id": "ST1076",
      "last_event_at": "2026-06-03T12:32:02.961748+00:00",
      "minutes_since_last": 24.27,
      "feed_status": "STALE"
    },
    {
      "store_id": "ST1008",
      "last_event_at": null,
      "minutes_since_last": null,
      "feed_status": "NO_DATA"
    }
  ],
  "total_events_ingested": 5,
  "trace_id": "..."
}
```

**Notes:**
- `status: degraded` is correct — ST1076 feed is STALE (no new events in 24 min), ST1008 has never received events
- `database.status: connected` confirms SQLite is working
- `trace_id` present in every response (structured logging working)

---

## Check 3 — GET /docs

**URL:** `http://localhost:8000/docs`  
**HTTP Status:** 200  
**Content-Type:** `text/html; charset=utf-8`  
**Result:** PASS

```
HTML preview: <!DOCTYPE html><html><head><link type="text/css" rel="stylesheet" href="https://cdn.jsdelivr.net/npm...
```

Swagger UI loads. Open `http://localhost:8000/docs` in any browser to use the interactive API.

> **Screenshot needed here:** Open `http://localhost:8000/docs` in browser for submission screenshot.

---

## Check 4 — POST /events/ingest

**URL:** `http://localhost:8000/events/ingest`  
**Method:** POST  
**Payload:** 5 events (ENTRY → ZONE_ENTER → ZONE_DWELL → BILLING_QUEUE_JOIN → EXIT) for visitor VIS_VERIFY_001  
**HTTP Status:** 200  
**Result:** PASS

```json
{
  "accepted": 5,
  "rejected": 0,
  "duplicates": 0,
  "errors": [],
  "trace_id": "c51e2b1b-192a-4496-aa1c-7849ab37b540",
  "ingested_at": "2026-06-03T12:56:23.748830+00:00"
}
```

**Idempotency test (same batch sent again):**
```json
{
  "accepted": 0,
  "rejected": 0,
  "duplicates": 5,
  "errors": [],
  "trace_id": "b04b0da1-ac3d-4643-8ead-6752008715cb",
  "ingested_at": "2026-06-03T12:56:25.817456+00:00"
}
```

Both assertions pass:
- First call: `accepted=5, rejected=0, duplicates=0` ✅
- Second call: `accepted=0, duplicates=5` ✅ (idempotent)

---

## Check 5 — GET /stores/ST1076/metrics

**URL:** `http://localhost:8000/stores/ST1076/metrics`  
**HTTP Status:** 200  
**Result:** PASS

```json
{
  "store_id": "ST1076",
  "date": "2026-06-03",
  "window": "today",
  "computed_at": "2026-06-03T12:56:27.887661+00:00",
  "unique_visitors": 2,
  "active_visitors": 0,
  "conversion_rate": 0.0,
  "converted_count": 0,
  "avg_dwell_seconds": 30.0,
  "queue_depth": 2,
  "abandonment_rate": 0.0,
  "dwell_by_zone": [
    {
      "zone_id": "PURPLLE_MUM_1076_Z01",
      "zone_name": "Left Shelf",
      "zone_type": "SHELF",
      "avg_dwell_seconds": 30.0,
      "visit_count": 2
    }
  ],
  "data_confidence": "LOW",
  "trace_id": "..."
}
```

**Values explained:**
- `unique_visitors: 2` — two test batches were ingested (one earlier, one in this run)
- `avg_dwell_seconds: 30.0` — from ZONE_DWELL events (30,000ms = 30s)
- `queue_depth: 2` — two BILLING_QUEUE_JOIN events with no matching exits
- `conversion_rate: 0.0` — no POS transaction matched within the 5-minute window (test timestamps don't match the CSV)
- `data_confidence: LOW` — fewer than 20 sessions (2 sessions) — correct

---

## Check 6 — GET /stores/ST1076/funnel

**URL:** `http://localhost:8000/stores/ST1076/funnel`  
**HTTP Status:** 200  
**Result:** PASS

```json
{
  "store_id": "ST1076",
  "date": "2026-06-03",
  "computed_at": "2026-06-03T12:56:29.969662+00:00",
  "funnel": [
    {
      "stage": "ENTRY",
      "stage_label": "Entered Store",
      "count": 2,
      "pct_of_entry": 100.0,
      "drop_off_pct": 0.0
    },
    {
      "stage": "ZONE_VISIT",
      "stage_label": "Visited Floor Zone",
      "count": 2,
      "pct_of_entry": 100.0,
      "drop_off_pct": 0.0
    },
    {
      "stage": "BILLING_QUEUE",
      "stage_label": "Joined Billing Queue",
      "count": 2,
      "pct_of_entry": 100.0,
      "drop_off_pct": 0.0
    },
    {
      "stage": "PURCHASE",
      "stage_label": "Completed Purchase",
      "count": 0,
      "pct_of_entry": 0.0,
      "drop_off_pct": 100.0
    }
  ],
  "summary": {
    "entry_to_zone_loss": 0.0,
    "zone_to_billing_loss": 0.0,
    "billing_to_purchase_loss": 100.0
  },
  "session_count": 2,
  "trace_id": "..."
}
```

**Assertions verified:**
- 4 stages present in correct order ✅
- Counts monotonically non-increasing (2, 2, 2, 0) ✅
- Drop-off at PURCHASE = 100% (no POS match in test data) ✅

---

## Check 7 — GET /stores/ST1076/heatmap

**URL:** `http://localhost:8000/stores/ST1076/heatmap`  
**HTTP Status:** 200  
**Result:** PASS

```json
{
  "store_id": "ST1076",
  "date": "2026-06-03",
  "window": "today",
  "computed_at": "2026-06-03T12:56:32.038867+00:00",
  "zones": [
    {
      "zone_id": "PURPLLE_MUM_1076_Z01",
      "zone_name": "Left Shelf",
      "zone_type": "SHELF",
      "visit_count": 2,
      "avg_dwell_seconds": 30.0,
      "visit_score": 100,
      "dwell_score": 100,
      "combined_score": 100,
      "is_dead_zone": false
    }
  ],
  "data_confidence": "LOW",
  "normalisation_basis": {
    "max_visit_count": 2,
    "max_avg_dwell_seconds": 30.0
  },
  "trace_id": "..."
}
```

**Assertions verified:**
- `visit_score: 100` (only one zone, so it gets max score) ✅
- `dwell_score: 100` ✅
- `combined_score: 100` ✅
- All scores in range 0–100 ✅

---

## Check 8 — GET /stores/ST1076/anomalies

**URL:** `http://localhost:8000/stores/ST1076/anomalies`  
**HTTP Status:** 200  
**Result:** PASS

```json
{
  "store_id": "ST1076",
  "computed_at": "2026-06-03T12:56:34.111770+00:00",
  "active_count": 5,
  "anomalies": [
    {
      "anomaly_id": "6dd35d3b-9b18-43ac-a04a-b78b51cfef75",
      "anomaly_type": "DEAD_ZONE",
      "severity": "INFO",
      "detected_at": "2026-06-03T12:32:55.398076+00:00",
      "resolved_at": null,
      "is_active": true,
      "zone_id": "PURPLLE_MUM_1076_Z03",
      "zone_name": "PURPLLE_MUM_1076_Z03",
      "metric_value": 30.0,
      "threshold_value": 30.0,
      "description": "Zone 'PURPLLE_MUM_1076_Z03' has had no visitor activity in the last 30 minutes.",
      "suggested_action": "Check camera feed for zone. Consider changing display or product placement."
    }
    ...4 more DEAD_ZONE anomalies for other unvisited zones...
  ],
  "trace_id": "..."
}
```

**Assertions verified:**
- `active_count: 5` matches `len(anomalies): 5` ✅
- All severities are valid (`INFO`, `WARN`, or `CRITICAL`) ✅
- All anomaly types are valid ✅
- `suggested_action` present on each anomaly ✅
- DEAD_ZONE anomalies correct — only Left Shelf was visited; 5 other zones had no activity ✅

---

## Check 9 — 404 on unknown store

**URL:** `http://localhost:8000/stores/UNKNOWN_STORE/metrics`  
**HTTP Status:** 404  
**Result:** PASS

```json
{
  "detail": {
    "error": "store_not_found",
    "detail": "Store 'UNKNOWN_STORE' is not registered in this system.",
    "known_stores": ["ST1076", "ST1008"]
  }
}
```

Store validation working correctly. Unknown stores return structured 404.

---

## Final Summary

| Check | HTTP | Result |
|---|---|---|
| 1. app.main:app exists | N/A | ✅ PASS |
| 2. GET /health | 200 | ✅ PASS |
| 3. GET /docs (HTML) | 200 | ✅ PASS |
| 4. POST /events/ingest (5 events) | 200 | ✅ PASS |
| 4b. POST /events/ingest (idempotency) | 200 | ✅ PASS |
| 5. GET /stores/ST1076/metrics | 200 | ✅ PASS |
| 6. GET /stores/ST1076/funnel | 200 | ✅ PASS |
| 7. GET /stores/ST1076/heatmap | 200 | ✅ PASS |
| 8. GET /stores/ST1076/anomalies | 200 | ✅ PASS |
| 9. Unknown store → 404 | 404 | ✅ PASS |
| **Total** | | ✅ **10/10 PASS** |

---

## Failures Found

**None.** All 10 checks passed with actual HTTP responses.

---

## Screenshots Needed for Submission

The following cannot be automated — capture these manually:

1. **Browser screenshot of `http://localhost:8000/docs`** — shows Swagger UI with all 6 endpoints listed
2. **Browser screenshot of `/docs` → POST /events/ingest → Execute** — shows 200 response
3. **Browser screenshot of `/docs` → GET /stores/ST1076/metrics → Execute** — shows metrics JSON

---

## How to Run This Verification Yourself

```bash
# Step 1 — navigate to the correct directory
cd "c:\Users\saafi\OneDrive\Desktop\AI-powered Store Intelligence System\store-intelligence"

# Step 2 — start the API
python -m uvicorn app.main:app --host 0.0.0.0 --port 8000

# Step 3 — in a second terminal, from the same directory:
python tests/verify_live.py
```

Expected output: `ALL CHECKS PASSED — SUBMISSION READY`
