# DESIGN.md — Store Intelligence System Architecture

## System Overview

The Store Intelligence System converts raw CCTV footage into actionable retail analytics. The pipeline has five stages:

```
Raw CCTV Clips
    → Detection Layer (YOLOv8 + ByteTrack)
    → Visitor Session Engine (Re-ID, group detection, state machine)
    → Event Stream (structured JSONL + HTTP POST)
    → FastAPI Analytics API (SQLite, metrics, anomaly detection)
    → Streamlit Live Dashboard
```

---

## Component Architecture

### Detection Layer (`pipeline/`)

**`detect.py`** — YOLOv8n inference per video frame. Filters to `class=0` (person) only. Outputs `(frame_id, track_id, bbox, confidence)` per detection.

**`tracker.py`** — ByteTrack wrapper (built into ultralytics). Maintains trajectory buffer of last 30 centroid positions per track_id. Direction classification at entry camera (inbound vs outbound centroid vector). Cross-camera dedup via 3-second time window.

**`zone_classifier.py`** — Loads `store_layout.json` zone polygons. Point-in-polygon test using shapely. Falls back to camera-name inference (CAM3/entry → ENTRY zone) when no polygon matches.

**`session_engine.py`** — State machine per visitor_id. Transitions: ENTRY → ZONE_ENTER/EXIT/DWELL → BILLING_QUEUE_JOIN/ABANDON → EXIT. 30-second dwell timer. Group detection: entries within 2-second window on same camera → shared group_id.

**`staff_classifier.py`** — HSV colour histogram of upper body bounding box region. Configurable hue range for uniform colour detection. Secondary heuristic: tracks active in all zones throughout clip → likely staff.

**`reentry_detector.py`** — Cosine similarity of trajectory fingerprint vectors between new ENTRY and recent EXITs. Threshold 0.65. If match found, emits REENTRY event with prior_session_id instead of new ENTRY.

---

### API Layer (`app/`)

**Architecture pattern:** Strict layered separation.
```
Route Handler (api/routers/) — thin, no logic
    ↓ calls
Service Layer (services/) — all business logic
    ↓ calls
Query Layer (database/queries/) — all SQL
    ↓ reads/writes
SQLite (data/store_intelligence.db)
```

No SQL exists outside `database/queries/`. No business logic exists in route handlers.

**`app/database/connection.py`** — Single shared aiosqlite connection per process lifetime. WAL mode + `synchronous=NORMAL`. Opens in FastAPI lifespan, closes on shutdown.

**`app/database/schema.py`** — All 4 CREATE TABLE + 18 CREATE INDEX statements. Idempotent (IF NOT EXISTS). Tables: `events`, `visitor_sessions`, `transactions`, `anomalies`.

**`app/services/event_ingestion_service.py`** — Core ingest pipeline. Dedup by event_id (INSERT OR IGNORE). POS correlation via in-memory index built from `pos_transactions.csv` at startup. Session lifecycle dispatched per event_type.

**`app/services/anomaly_service.py`** — Stateless rule engine. Re-evaluates all four anomaly conditions (queue spike, conversion drop, dead zone, stale feed) on every request. Inserts anomaly rows only when condition is newly detected (dedup guard via `get_active_anomaly_by_type`).

---

### Analytics Engine (`app/analytics/`)

Background task layer that runs the monitors and anomaly detector on configurable intervals without blocking API requests.

- **`queue_monitor.py`** — polls queue depth every 15s, maintains in-memory `QueueSnapshot` cache per store
- **`conversion_monitor.py`** — polls conversion rate every 60s, maintains 60-entry rolling history deque per store for trend sparkline
- **`anomaly_detector.py`** — runs `anomaly_service.get_anomalies` for all stores every 60s, fires registered callbacks (WebSocket broadcast)
- **`scheduler.py`** — `asyncio.create_task()` loop manager, started in FastAPI lifespan

---

## AI-Assisted Decisions

### 1. ByteTrack Over DeepSORT for Re-ID

**Question explored with AI:** Which tracker handles occlusion better in crowded retail environments — ByteTrack or DeepSORT?

**AI suggestion:** ByteTrack was suggested because it uses a two-buffer approach (high and low confidence detections) that handles momentary occlusion better than DeepSORT's single-threshold approach. It also has zero extra dependencies since ultralytics ships it natively.

**Decision:** Agreed with AI. ByteTrack chosen. The trajectory-based Re-ID (rather than embedding-based) was also consistent with ByteTrack's design philosophy — appearance features not available because faces are blurred.

**Override:** AI initially suggested using OSNet/torchreid for appearance-based Re-ID. Overrode this: blurred faces make appearance features unreliable, and the GPU dependency would break the Docker acceptance gate on reviewer machines.

---

### 2. SQLite WAL Mode for Concurrent Access

**Question explored with AI:** How do we prevent the periodic analytics background tasks from blocking API reads?

**AI suggestion:** Use WAL (Write-Ahead Logging) mode which allows concurrent readers with a single writer, unlike the default rollback journal which serialises all access.

**Decision:** Agreed. Implemented in `connection.py` with `PRAGMA journal_mode=WAL` and `PRAGMA synchronous=NORMAL`. The `synchronous=NORMAL` trade-off (slightly reduced durability vs FULL) is acceptable because event data can be replayed from the pipeline JSONL file.

---

### 3. Stateless Anomaly Service vs Event-Driven

**Question explored with AI:** Should the anomaly service maintain state between requests, or recompute fresh on every call?

**AI suggestion:** Event-driven approach — only compute when events arrive, maintain state in memory.

**Decision:** Disagreed with AI and chose stateless recomputation instead. Reasoning: stateful anomaly detection would require careful handling of server restarts, state corruption, and race conditions between the background scheduler and API requests. The stateless approach (re-query DB on every call) is simpler, correct by construction, and fast enough for SQLite with proper indexes. At 40 stores this would need caching — noted in CHOICES.md.

---

## Data Flow

### Event Ingestion Flow
```
POST /events/ingest (batch 1-500)
    → Pydantic discriminated union validation
    → Dedup check: SELECT event_id IN (batch)
    → INSERT OR IGNORE into events table
    → Session dispatch (ENTRY/EXIT/REENTRY/ZONE_ENTER/BILLING_QUEUE_JOIN)
    → POS correlation attempt for BILLING events
    → WebSocket broadcast (dashboard update)
    → Return IngestResponse {accepted, rejected, duplicates}
```

### POS Correlation Flow
```
On startup: load pos_transactions.csv → build index
    {store_id → sorted [(transaction_ts, basket_value)]}

On BILLING_QUEUE_JOIN event:
    Search index for store_id, billing_ts ≤ txn_ts ≤ billing_ts + 5min
    If match found: UPDATE visitor_sessions SET converted=1, basket_value_inr=X
```

### Funnel Query Flow
```
GET /stores/{id}/funnel
    → get_all_funnel_counts(conn, store_id, since)
      SELECT COUNT(*), SUM(reached_zone), SUM(reached_billing), SUM(converted)
      FROM visitor_sessions WHERE is_staff=0 AND is_reentry=0
    → Python: compute drop-off percentages, clamp monotonically non-increasing
    → Return FunnelResponse
```

---

## Known Limitations

1. **SQLite at 40 stores:** At production scale (40 live stores), SQLite WAL would become a bottleneck at high write throughput. PostgreSQL with connection pooling (asyncpg) would be the production choice. The schema is designed to be portable.

2. **In-memory POS index:** The POS correlation index lives in the process. If the API restarts, it reloads from CSV. At scale, this would be a Redis sorted set.

3. **Re-ID at camera overlap:** The current trajectory fingerprint approach degrades when two people swap positions within 2 seconds in the camera overlap zone. Confidence is flagged low rather than hard-rejected.

4. **Health endpoint global DB connection:** `build_health_response` calls `get_db_connection()` directly (global singleton) rather than via `Depends(get_db)`. This is an intentional design choice — the health endpoint must respond even during request processing, and it cannot yield a Depends connection from outside a request context.
