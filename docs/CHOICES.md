# CHOICES.md — Technical Decision Rationale

## Decision 1: Detection Model — YOLOv8n

### Options Considered

| Model | Pros | Cons |
|---|---|---|
| YOLOv8n (nano) | Fast on CPU, zero extra deps via ultralytics, ByteTrack built-in | Lower mAP than larger variants |
| YOLOv8m (medium) | Better accuracy | 4× slower, fails CPU-only reviewer environments |
| RT-DETR | State-of-the-art accuracy | Heavy, requires separate install, no built-in tracker |
| MediaPipe | Lightweight | Not designed for tracking, poor occlusion handling |

### What AI Suggested

Claude (via conversation) suggested YOLOv8m as the baseline and RT-DETR for best accuracy. It noted that nano would struggle with partial occlusion cases in the billing clip.

### What I Chose and Why

YOLOv8n. The submission acceptance gate requires `docker compose up` to work on a clean machine with no GPU guaranteed. A model that runs on CPU is non-negotiable for submission. The accuracy trade-off is handled by:
- Lowering the confidence emission threshold to 0.25 (catching more detections)
- Flagging low-confidence events rather than dropping them
- Applying ByteTrack's low-confidence buffer which recovers partially occluded tracks

If GPU were guaranteed, YOLOv8m would be the first upgrade. RT-DETR would be the production choice at 40 stores with dedicated inference hardware.

### VLM Usage

GPT-4V was tested for zone classification (prompt: "Given this frame from a retail store camera, which product zone is this person standing in?"). Results were inconsistent across lighting conditions and too slow for 15fps processing. Chose rule-based point-in-polygon with shapely instead. The VLM approach would work as a one-time zone calibration tool (sending a sample frame per zone to label the polygon boundaries) — noted for future work.

---

## Decision 2: Event Schema Design

### Options Considered

**Option A:** Single flat schema for all event types.  
**Option B:** Separate schema per event type with shared base fields.  
**Option C:** Discriminated union (Pydantic v2) with per-type Literal discriminator.

### What AI Suggested

AI suggested Option A (flat schema) as the simplest approach — all fields optional, one model. It noted this reduces client-side complexity.

### What I Chose and Why

Option C — discriminated union. Overrode the AI suggestion because:

1. **Validation correctness:** A flat schema cannot enforce that `dwell_ms=0` on ZONE_ENTER or that `queue_depth ≥ 1` on BILLING_QUEUE_JOIN. These invariants are business rules, not optional fields.

2. **Pydantic v2 routing:** The discriminated union routes each incoming dict to the correct model using `event_type` as the discriminator. This means invalid events are rejected at parse time with structured error messages, not at DB insert time with opaque constraint failures.

3. **Type safety:** Each event type has exactly the fields it needs. No nullable fields carrying zero meaning for most event types.

**Schema alignment decision:** The actual `sample_eventsbe42122.jsonl` uses different field names than the problem statement PDF (e.g. `id_token` vs `visitor_id`, `event_time` vs `timestamp`). The schema was designed to match the sample file format, which is what `assertions.py` tests against.

---

## Decision 3: API Architecture — Stateless Anomaly Recomputation

### Options Considered

**Option A:** Compute anomalies once per minute in background, cache result, serve from cache.  
**Option B:** Re-evaluate all anomaly conditions fresh on every `/anomalies` request.  
**Option C:** Event-driven — only evaluate when new events arrive.

### What AI Suggested

AI suggested Option C (event-driven) as most efficient: run anomaly checks only when new events are ingested via POST /events/ingest, store results, serve from DB.

### What I Chose and Why

Option B — stateless recomputation. Overrode the AI suggestion because:

1. **Correctness over time:** STALE_FEED and DEAD_ZONE anomalies are time-based — they can trigger even when no new events arrive. An event-driven approach would never detect them.

2. **Simplicity:** Stateless means no cache invalidation logic, no race conditions between background task and API request, no state loss on restart.

3. **Performance is acceptable:** With proper SQLite indexes (on `store_id + timestamp`, `store_id + is_active`), all four checks complete in under 10ms on a populated DB. At 40 stores the background `anomaly_detector.run_once()` already handles periodic computation — the API endpoint just reads the results.

**Production upgrade path:** At 40+ stores with high query volume, Option A (background compute + cache) would be the right choice. The existing `analytics/anomaly_detector.py` already implements this pattern — wiring it to a Redis cache would be the next step.

### Scale consideration

At 40 live stores sending events at 15fps with 3 cameras each:
- Ingest rate: ~1,800 events/second peak
- SQLite WAL can handle ~10k writes/second on SSD
- Bottleneck would be the conversion stats query (full scan of visitor_sessions filtered by date)
- Fix: materialized daily summary table updated incrementally on ENTRY/EXIT events
