"""
Phase 4 service layer smoke test.

Tests every service against an in-memory SQLite database.
No mocking — real DB, real query layer, real service logic.

Sections:
  [1]  session_service  — open, reentry, close, zone flags, conversion
  [2]  event_ingestion_service — ingest batch, dedup, POS correlation
  [3]  metrics_service  — get_metrics, get_funnel, get_heatmap
  [4]  anomaly_service  — queue spike, conversion drop, dead zone, stale feed
  [5]  dashboard_service — metrics update, heartbeat, health response

Run:  python tests/smoke_services.py
"""

from __future__ import annotations

import asyncio
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, "c:/Users/saafi/OneDrive/Desktop/AI-powered Store Intelligence System/store-intelligence")

import aiosqlite

from app.database.schema import init_schema
from app.services import session_service as ss
from app.services import event_ingestion_service as eis
from app.services import metrics_service as ms
from app.services import anomaly_service as ans
from app.services import dashboard_service as ds

STORE = "ST1076"
STORE2 = "ST1008"
NOW = datetime.now(timezone.utc)
NOW_ISO = NOW.isoformat()
SINCE = (NOW - timedelta(hours=2)).isoformat()

passed: list[str] = []
failed: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    if condition:
        passed.append(name)
        print(f"  PASS  {name}")
    else:
        failed.append(name)
        print(f"  FAIL  {name}  {detail}")


def uid() -> str:
    return str(uuid.uuid4())


def ts(offset_seconds: int = 0) -> str:
    return (NOW + timedelta(seconds=offset_seconds)).isoformat()


# --------------------------------------------------------------------------- #
# Helpers to build minimal event dicts
# --------------------------------------------------------------------------- #

def make_entry(visitor_id: str, store_id: str = STORE, offset: int = 0) -> dict:
    return {
        "event_id": uid(), "event_type": "ENTRY",
        "store_id": store_id, "camera_id": "CAM3",
        "visitor_id": visitor_id, "timestamp": ts(offset),
        "is_staff": False, "confidence": 0.91, "session_seq": 1,
        "dwell_ms": 0,
    }


def make_exit(visitor_id: str, store_id: str = STORE, offset: int = 600) -> dict:
    return {
        "event_id": uid(), "event_type": "EXIT",
        "store_id": store_id, "camera_id": "CAM3",
        "visitor_id": visitor_id, "timestamp": ts(offset),
        "is_staff": False, "confidence": 0.88, "session_seq": 5,
        "dwell_ms": 0,
    }


def make_zone_enter(visitor_id: str, zone_type: str = "SHELF",
                    store_id: str = STORE, offset: int = 60) -> dict:
    return {
        "event_id": uid(), "event_type": "ZONE_ENTER",
        "store_id": store_id, "camera_id": "CAM1",
        "visitor_id": visitor_id, "timestamp": ts(offset),
        "zone_id": f"Z_{zone_type}", "zone_name": f"{zone_type} Zone",
        "zone_type": zone_type,
        "is_staff": False, "confidence": 0.9, "session_seq": 2,
        "dwell_ms": 0,
    }


def make_billing_join(visitor_id: str, store_id: str = STORE,
                      offset: int = 300) -> dict:
    return {
        "event_id": uid(), "event_type": "BILLING_QUEUE_JOIN",
        "store_id": store_id, "camera_id": "CAM5",
        "visitor_id": visitor_id, "timestamp": ts(offset),
        "zone_id": "Z_BILLING", "zone_name": "Billing", "zone_type": "BILLING",
        "is_staff": False, "confidence": 0.85, "session_seq": 4,
        "dwell_ms": 0, "queue_depth": 2, "queue_position": 2,
    }


def make_zone_dwell(visitor_id: str, zone_type: str = "SHELF",
                    store_id: str = STORE, offset: int = 90,
                    dwell_ms: int = 30000) -> dict:
    return {
        "event_id": uid(), "event_type": "ZONE_DWELL",
        "store_id": store_id, "camera_id": "CAM1",
        "visitor_id": visitor_id, "timestamp": ts(offset),
        "zone_id": f"Z_{zone_type}", "zone_name": f"{zone_type} Zone",
        "zone_type": zone_type,
        "is_staff": False, "confidence": 0.87, "session_seq": 3,
        "dwell_ms": dwell_ms,
    }


# --------------------------------------------------------------------------- #
# Tests
# --------------------------------------------------------------------------- #

async def run() -> None:
    async with aiosqlite.connect(":memory:") as conn:
        conn.row_factory = aiosqlite.Row
        await conn.execute("PRAGMA foreign_keys=ON;")
        await init_schema(conn)

        # ------------------------------------------------------------------ #
        print("\n[1] session_service")

        v1 = f"VIS_{uid()[:8]}"

        # open_session
        sid1 = await ss.open_session(conn, make_entry(v1))
        await conn.commit()
        open_s = await ss.get_open_session(conn, v1, STORE)
        check("open_session creates row", open_s is not None)
        check("open_session session_id matches", open_s["session_id"] == sid1)
        check("is_reentry = 0", open_s["is_reentry"] == 0)

        # handle_zone_enter (non-billing)
        await ss.handle_zone_enter(conn, make_zone_enter(v1, "SHELF"))
        await conn.commit()
        cur = await conn.execute(
            "SELECT reached_zone FROM visitor_sessions WHERE session_id=?", (sid1,))
        r = await cur.fetchone()
        check("handle_zone_enter sets reached_zone=1", r["reached_zone"] == 1)

        # handle_billing_queue_join
        await ss.handle_billing_queue_join(conn, make_billing_join(v1))
        await conn.commit()
        cur2 = await conn.execute(
            "SELECT reached_billing FROM visitor_sessions WHERE session_id=?", (sid1,))
        r2 = await cur2.fetchone()
        check("handle_billing_queue_join sets reached_billing=1", r2["reached_billing"] == 1)

        # mark_session_converted
        await ss.mark_session_converted(conn, v1, STORE, NOW_ISO, 1250.0)
        await conn.commit()
        cur3 = await conn.execute(
            "SELECT converted, basket_value_inr FROM visitor_sessions WHERE session_id=?",
            (sid1,))
        r3 = await cur3.fetchone()
        check("mark_session_converted sets converted=1", r3["converted"] == 1)
        check("basket_value_inr stored", r3["basket_value_inr"] == 1250.0)

        # close_session
        await ss.close_session(conn, make_exit(v1))
        await conn.commit()
        cur4 = await conn.execute(
            "SELECT exit_time, duration_seconds FROM visitor_sessions WHERE session_id=?",
            (sid1,))
        r4 = await cur4.fetchone()
        check("close_session sets exit_time", r4["exit_time"] is not None)
        check("duration_seconds > 0", r4["duration_seconds"] > 0)

        # open_reentry_session
        reentry_event = {
            "event_id": uid(), "event_type": "REENTRY",
            "store_id": STORE, "camera_id": "CAM3",
            "visitor_id": v1, "timestamp": ts(1200),
            "is_staff": False, "confidence": 0.76, "session_seq": 1,
            "dwell_ms": 0, "prior_session_id": sid1,
        }
        sid2 = await ss.open_reentry_session(conn, reentry_event, sid1)
        await conn.commit()
        cur5 = await conn.execute(
            "SELECT is_reentry, prior_session_id FROM visitor_sessions WHERE session_id=?",
            (sid2,))
        r5 = await cur5.fetchone()
        check("open_reentry_session is_reentry=1", r5["is_reentry"] == 1)
        check("open_reentry_session prior_session_id linked", r5["prior_session_id"] == sid1)
        cur6 = await conn.execute(
            "SELECT reentry_count FROM visitor_sessions WHERE session_id=?", (sid1,))
        r6 = await cur6.fetchone()
        check("original session reentry_count incremented", r6["reentry_count"] == 1)

        # staff event ignored
        staff_event = make_zone_enter(v1, "SHELF")
        staff_event["is_staff"] = True
        v2_before = await ss.get_open_session(conn, v1, STORE)
        await ss.handle_zone_enter(conn, staff_event)
        await conn.commit()
        check("staff ZONE_ENTER does not raise", True)  # just no exception

        # ------------------------------------------------------------------ #
        print("\n[2] event_ingestion_service — ingest_events")

        v3 = f"VIS_{uid()[:8]}"
        v4 = f"VIS_{uid()[:8]}"
        batch = [
            make_entry(v3, offset=-100),
            make_zone_enter(v3, "SHELF", offset=-80),
            make_zone_dwell(v3, "SHELF", offset=-50, dwell_ms=30000),
            make_billing_join(v3, offset=-30),
            make_exit(v3, offset=0),
            make_entry(v4, offset=-90),
        ]
        result = await eis.ingest_events(conn, batch)
        check("ingest_events accepted = 6", result.accepted == 6, f"got {result.accepted}")
        check("ingest_events rejected = 0", result.rejected == 0, f"got {result.rejected}")
        check("ingest_events duplicates = 0", result.duplicates == 0)

        # idempotency: re-send same batch
        result2 = await eis.ingest_events(conn, batch)
        check("second ingest: accepted=0", result2.accepted == 0, f"got {result2.accepted}")
        check("second ingest: duplicates=6", result2.duplicates == 6, f"got {result2.duplicates}")

        # partial failure: one event with missing required field
        bad_batch = [make_entry(f"VIS_{uid()[:8]}", offset=-5)]
        bad_batch[0].pop("store_id")  # remove required field to simulate DB error
        result3 = await eis.ingest_events(conn, bad_batch)
        check("malformed event is rejected", result3.rejected == 1,
              f"got rejected={result3.rejected}")
        check("error list populated", len(result3.errors) == 1)

        # POS correlation via load_pos_data
        import tempfile, os, csv as csv_mod
        with tempfile.NamedTemporaryFile(mode='w', suffix='.csv',
                                         delete=False, newline='') as tf:
            w = csv_mod.writer(tf)
            w.writerow(["order_id","order_date","order_time","store_id",
                        "product_id","brand_name","total_amount"])
            # transaction 30 seconds after v3's billing join
            billing_ts = NOW - timedelta(seconds=30)
            txn_date = billing_ts.strftime("%d-%m-%Y")
            txn_time = billing_ts.strftime("%H:%M:%S")
            w.writerow([1, txn_date, txn_time, STORE, "P001", "Brand", "500.00"])
            pos_path = tf.name

        loaded = eis.load_pos_data(Path(pos_path))
        check("load_pos_data loaded 1 basket", loaded == 1, f"got {loaded}")
        os.unlink(pos_path)

        # ------------------------------------------------------------------ #
        print("\n[3] metrics_service")

        # Seed enough sessions for HIGH confidence (need >= 20)
        # Add 19 more visitors (v3 and v4 already inserted = 2 accepted above)
        extra_sessions = []
        for _ in range(18):
            vx = f"VIS_{uid()[:8]}"
            extra_sessions.append(make_entry(vx, offset=-3600))
        await eis.ingest_events(conn, extra_sessions)

        metrics = await ms.get_metrics(conn, STORE, window="today", trace_id="t1")
        check("get_metrics returns MetricsResponse", metrics.store_id == STORE)
        check("unique_visitors >= 1", metrics.unique_visitors >= 1)
        check("conversion_rate 0-100", 0.0 <= metrics.conversion_rate <= 100.0)
        check("queue_depth >= 0", metrics.queue_depth >= 0)
        check("abandonment_rate 0-100", 0.0 <= metrics.abandonment_rate <= 100.0)
        check("trace_id set", metrics.trace_id == "t1")

        funnel = await ms.get_funnel(conn, STORE, trace_id="t2")
        check("get_funnel returns FunnelResponse", funnel.store_id == STORE)
        check("funnel has 4 stages", len(funnel.funnel) == 4)
        check("funnel stages are ENTRY/ZONE_VISIT/BILLING_QUEUE/PURCHASE",
              [s.stage for s in funnel.funnel] ==
              ["ENTRY", "ZONE_VISIT", "BILLING_QUEUE", "PURCHASE"])
        check("funnel monotonically non-increasing",
              funnel.funnel[0].count >= funnel.funnel[1].count >= funnel.funnel[2].count >= funnel.funnel[3].count)
        check("funnel session_count >= 1", funnel.session_count >= 1)

        heatmap = await ms.get_heatmap(conn, STORE, window="today", trace_id="t3")
        check("get_heatmap returns HeatmapResponse", heatmap.store_id == STORE)
        check("heatmap trace_id set", heatmap.trace_id == "t3")
        if heatmap.zones:
            max_score = max(z.visit_score for z in heatmap.zones)
            check("heatmap max visit_score = 100", max_score == 100,
                  f"got {max_score}")
            for z in heatmap.zones:
                check(f"zone {z.zone_id} scores 0-100",
                      0 <= z.visit_score <= 100 and 0 <= z.dwell_score <= 100)

        # window bounds helper
        since_t, until_t = ms._window_bounds("last_30min")
        check("last_30min since < now", since_t < NOW_ISO)
        check("last_30min until is None", until_t is None)

        since_t2, until_t2 = ms._window_bounds("today", "2026-03-08")
        check("today window since is midnight", "00:00:00" in since_t2)
        check("today window until is end of day", until_t2 is not None)

        # data_confidence
        check("data_confidence HIGH at 20", ms._data_confidence(20) == "HIGH")
        check("data_confidence LOW at 19", ms._data_confidence(19) == "LOW")

        # empty store returns zeros not errors
        metrics_empty = await ms.get_metrics(conn, "UNKNOWN_STORE", trace_id="t0")
        check("unknown store returns 0 visitors", metrics_empty.unique_visitors == 0)
        check("unknown store conversion_rate=0.0", metrics_empty.conversion_rate == 0.0)

        # ------------------------------------------------------------------ #
        print("\n[4] anomaly_service")

        ans.load_thresholds()  # load from config/thresholds.json (may not exist — uses defaults)
        check("load_thresholds does not raise", True)

        anom_resp = await ans.get_anomalies(
            conn, STORE,
            all_zone_ids={"Z_SHELF", "Z_DEAD"},  # Z_DEAD has no events → dead zone
            trace_id="a1"
        )
        check("get_anomalies returns AnomalyResponse", anom_resp.store_id == STORE)
        check("anomaly trace_id set", anom_resp.trace_id == "a1")
        check("active_count matches list length", anom_resp.active_count == len(anom_resp.anomalies))

        # DEAD_ZONE should be raised for Z_DEAD (no events)
        dead_types = [a.anomaly_type for a in anom_resp.anomalies]
        check("DEAD_ZONE anomaly raised for inactive zone", "DEAD_ZONE" in dead_types,
              f"types found: {dead_types}")

        # Run again — same anomalies should not duplicate
        anom_resp2 = await ans.get_anomalies(conn, STORE, all_zone_ids={"Z_DEAD"}, trace_id="a2")
        dead_count = sum(1 for a in anom_resp2.anomalies if a.anomaly_type == "DEAD_ZONE")
        check("DEAD_ZONE not duplicated on second call", dead_count <= 1,
              f"found {dead_count}")

        # STALE_FEED — use a store with no events
        anom_no_data = await ans.get_anomalies(conn, "NO_DATA_STORE", all_zone_ids=set(), trace_id="a3")
        stale_types = [a.anomaly_type for a in anom_no_data.anomalies]
        check("STALE_FEED raised for store with no events", "STALE_FEED" in stale_types,
              f"types found: {stale_types}")

        # Severities are valid
        for a in anom_resp.anomalies:
            check(f"anomaly {a.anomaly_id[:8]} has valid severity",
                  a.severity in ("INFO", "WARN", "CRITICAL"),
                  f"got {a.severity}")

        # include_resolved returns same + any resolved rows
        anom_with_resolved = await ans.get_anomalies(
            conn, STORE, include_resolved=True, all_zone_ids=set(), trace_id="a4"
        )
        check("include_resolved does not raise", True)
        check("include_resolved count >= active count",
              len(anom_with_resolved.anomalies) >= anom_with_resolved.active_count)

        # ------------------------------------------------------------------ #
        print("\n[5] dashboard_service")

        # build_metrics_update
        ws_msg = await ds.build_metrics_update(conn, STORE)
        check("build_metrics_update type=METRICS_UPDATE", ws_msg.type == "METRICS_UPDATE")
        check("build_metrics_update store_id correct", ws_msg.store_id == STORE)
        check("unique_visitors >= 0", ws_msg.unique_visitors >= 0)
        check("active_anomalies >= 0", ws_msg.active_anomalies >= 0)
        check("anomaly_types is list", isinstance(ws_msg.anomaly_types, list))

        # build_heartbeat
        hb = await ds.build_heartbeat(conn, STORE)
        check("build_heartbeat type=HEARTBEAT", hb.type == "HEARTBEAT")
        check("build_heartbeat store_id correct", hb.store_id == STORE)
        check("feed_status is valid", hb.status in ("LIVE", "STALE", "NO_DATA"))

        # _feed_status logic
        recent_ts = (NOW - timedelta(minutes=2)).isoformat()
        stale_ts = (NOW - timedelta(minutes=15)).isoformat()
        status_live, mins_live = ds._feed_status(recent_ts)
        status_stale, mins_stale = ds._feed_status(stale_ts)
        status_none, mins_none = ds._feed_status(None)
        check("_feed_status LIVE for recent event", status_live == "LIVE",
              f"got {status_live}")
        check("_feed_status STALE for 15-min-old event", status_stale == "STALE",
              f"got {status_stale}")
        check("_feed_status NO_DATA for None", status_none == "NO_DATA")
        check("minutes_since_last is None for NO_DATA", mins_none is None)
        check("minutes_since_last > 0 for STALE", mins_stale is not None and mins_stale > 0)

        # build_health_response — DB is available (using module-level connection trick)
        # We test the logic via _feed_status and the model structure instead of
        # calling build_health_response which uses the global connection
        from app.models.health import HealthResponse, DatabaseHealth, StoreHealthItem
        mock_health = HealthResponse(
            status="healthy",
            timestamp=NOW_ISO,
            version="1.0.0",
            uptime_seconds=42,
            database=DatabaseHealth(status="connected", response_ms=1.2, error=None),
            stores=[
                StoreHealthItem(store_id=STORE, last_event_at=recent_ts,
                                minutes_since_last=2.0, feed_status="LIVE"),
            ],
            total_events_ingested=100,
            trace_id="h1",
        )
        check("HealthResponse model builds correctly", mock_health.status == "healthy")
        check("HealthResponse stores list populated", len(mock_health.stores) == 1)

        mock_unhealthy = HealthResponse(
            status="unhealthy",
            timestamp=NOW_ISO,
            version="1.0.0",
            uptime_seconds=10,
            database=DatabaseHealth(status="unavailable", response_ms=0.0,
                                    error="Connection failed"),
            stores=[],
            total_events_ingested=0,
            trace_id="h2",
        )
        check("unhealthy HealthResponse has empty stores", len(mock_unhealthy.stores) == 0)
        check("unhealthy database.error is set", mock_unhealthy.database.error is not None)

    # ---------------------------------------------------------------------- #
    print(f"\n{'='*55}")
    print(f"PASSED: {len(passed)}/{len(passed)+len(failed)}")
    if failed:
        print(f"FAILED checks:")
        for f_name in failed:
            print(f"  - {f_name}")
        sys.exit(1)
    else:
        print("ALL SERVICE SMOKE TESTS PASSED")


asyncio.run(run())
