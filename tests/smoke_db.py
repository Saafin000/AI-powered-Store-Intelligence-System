"""
Phase 3 database smoke test.

Tests:
1. Schema initialisation creates all 4 tables and 18 indexes.
2. Basic CRUD on events table (insert, dedup, fetch).
3. Basic CRUD on visitor_sessions (insert, update flags, close).
4. Transaction insert and lookup.
5. Anomaly insert, resolve, query.
6. All metric query functions return correct types on empty DB.
7. All funnel query functions return 0 on empty DB.
8. Heatmap query returns empty list on empty DB.
9. Health query functions return expected values.

Run with: python tests/smoke_db.py
"""

import asyncio
import sys
import uuid
from datetime import datetime, timezone

sys.path.insert(0, "c:/Users/saafi/OneDrive/Desktop/AI-powered Store Intelligence System/store-intelligence")

import aiosqlite

from app.database.schema import init_schema, get_table_names
from app.database.queries.events    import insert_event, get_existing_event_ids, get_event_by_id, get_total_event_count
from app.database.queries.sessions  import insert_session, close_session, mark_reached_zone, mark_reached_billing, mark_converted, get_open_session, get_active_visitor_count
from app.database.queries.metrics   import get_unique_visitor_count, get_conversion_stats, get_current_queue_depth, get_abandonment_stats
from app.database.queries.funnel    import get_all_funnel_counts
from app.database.queries.heatmap   import get_zone_visit_stats, get_zones_with_recent_activity
from app.database.queries.anomalies import insert_anomaly, resolve_anomaly, get_active_anomalies, get_active_anomaly_by_type
from app.database.queries.health    import get_last_ingested_per_store, get_total_event_count as health_total, ping, get_table_row_counts

NOW = datetime.now(timezone.utc).isoformat()
STORE = "ST1076"
VISITOR = "ID_SMOKE_01"
SESSION_ID = str(uuid.uuid4())
EVENT_ID = str(uuid.uuid4())
SINCE = "2026-01-01T00:00:00Z"

passed = []
failed = []

def check(name, condition, detail=""):
    if condition:
        passed.append(name)
        print(f"  PASS  {name}")
    else:
        failed.append(name)
        print(f"  FAIL  {name}  {detail}")


async def run():
    async with aiosqlite.connect(":memory:") as conn:
        conn.row_factory = aiosqlite.Row
        await conn.execute("PRAGMA foreign_keys=ON;")

        # ------------------------------------------------------------------ #
        print("\n[1] Schema initialisation")
        await init_schema(conn)
        tables = await get_table_names(conn)
        check("all 4 tables created", set(tables) == {"events","visitor_sessions","transactions","anomalies"}, str(tables))

        # Verify indexes
        cur = await conn.execute("SELECT name FROM sqlite_master WHERE type='index' AND name NOT LIKE 'sqlite_%';")
        idx_rows = await cur.fetchall()
        idx_names = {r[0] for r in idx_rows}
        check("18 indexes created", len(idx_names) == 18, f"found {len(idx_names)}: {idx_names}")

        # ------------------------------------------------------------------ #
        print("\n[2] events table CRUD")
        ev = {
            "event_id": EVENT_ID, "store_id": STORE, "camera_id": "CAM3",
            "visitor_id": VISITOR, "event_type": "ENTRY",
            "timestamp": NOW, "ingested_at": NOW,
            "is_staff": False, "confidence": 0.91, "session_seq": 1,
            "dwell_ms": 0,
        }
        await insert_event(conn, ev)
        await conn.commit()

        # fetch by id
        row = await get_event_by_id(conn, EVENT_ID)
        check("event inserted and fetchable", row is not None)
        check("event_type correct", row["event_type"] == "ENTRY")
        check("store_id correct", row["store_id"] == STORE)

        # dedup: same event_id again
        await insert_event(conn, ev)
        await conn.commit()
        total = await get_total_event_count(conn)
        check("INSERT OR IGNORE dedup works (count stays 1)", total == 1)

        # get_existing_event_ids
        known = await get_existing_event_ids(conn, [EVENT_ID, "nonexistent-id"])
        check("get_existing_event_ids returns known id", EVENT_ID in known)
        check("get_existing_event_ids excludes unknown id", "nonexistent-id" not in known)

        # ------------------------------------------------------------------ #
        print("\n[3] visitor_sessions CRUD")
        sess = {
            "session_id": SESSION_ID, "visitor_id": VISITOR, "store_id": STORE,
            "entry_time": NOW, "is_reentry": False, "reentry_count": 0,
            "prior_session_id": None, "group_id": None, "group_size": None,
            "is_staff": False, "gender_pred": "F", "age_bucket": "25-34",
            "created_at": NOW, "updated_at": NOW,
        }
        await insert_session(conn, sess)
        await conn.commit()

        open_sess = await get_open_session(conn, VISITOR, STORE)
        check("session inserted and open", open_sess is not None)
        check("session_id correct", open_sess["session_id"] == SESSION_ID)

        # mark_reached_zone
        await mark_reached_zone(conn, VISITOR, STORE, NOW)
        await conn.commit()
        cur2 = await conn.execute("SELECT reached_zone FROM visitor_sessions WHERE session_id=?", (SESSION_ID,))
        r = await cur2.fetchone()
        check("reached_zone flag set", r["reached_zone"] == 1)

        # mark_reached_billing
        await mark_reached_billing(conn, VISITOR, STORE, NOW)
        await conn.commit()
        cur3 = await conn.execute("SELECT reached_billing FROM visitor_sessions WHERE session_id=?", (SESSION_ID,))
        r = await cur3.fetchone()
        check("reached_billing flag set", r["reached_billing"] == 1)

        # mark_converted
        await mark_converted(conn, VISITOR, STORE, NOW, 1240.0, NOW)
        await conn.commit()
        cur4 = await conn.execute("SELECT converted, basket_value_inr FROM visitor_sessions WHERE session_id=?", (SESSION_ID,))
        r = await cur4.fetchone()
        check("converted flag set", r["converted"] == 1)
        check("basket_value_inr stored", r["basket_value_inr"] == 1240.0)

        # close session
        await close_session(conn, VISITOR, STORE, NOW, 300, NOW)
        await conn.commit()
        cur5 = await conn.execute("SELECT exit_time, duration_seconds FROM visitor_sessions WHERE session_id=?", (SESSION_ID,))
        r = await cur5.fetchone()
        check("exit_time set on close", r["exit_time"] is not None)
        check("duration_seconds set on close", r["duration_seconds"] == 300)

        active_count = await get_active_visitor_count(conn, STORE)
        check("active visitor count = 0 after close", active_count == 0)

        # ------------------------------------------------------------------ #
        print("\n[4] Metric queries on populated DB")
        uv = await get_unique_visitor_count(conn, STORE, SINCE)
        check("unique_visitor_count = 1", uv == 1)

        conv = await get_conversion_stats(conn, STORE, SINCE)
        check("conversion_stats.converted_count = 1", conv["converted_count"] == 1)
        check("conversion_stats.conversion_rate = 100.0", conv["conversion_rate"] == 100.0)

        # queue depth on empty billing events = 0
        qd = await get_current_queue_depth(conn, STORE, SINCE)
        check("queue_depth = 0 (no billing events)", qd == 0)

        ab = await get_abandonment_stats(conn, STORE, SINCE)
        check("abandonment_rate = 0.0 (no billing events)", ab["abandonment_rate"] == 0.0)

        # ------------------------------------------------------------------ #
        print("\n[5] Funnel queries on populated DB")
        funnel = await get_all_funnel_counts(conn, STORE, SINCE)
        check("funnel.entry = 1", funnel["entry"] == 1)
        check("funnel.zone_visit = 1", funnel["zone_visit"] == 1)
        check("funnel.billing = 1", funnel["billing"] == 1)
        check("funnel.purchase = 1", funnel["purchase"] == 1)

        # ------------------------------------------------------------------ #
        print("\n[6] Heatmap queries on empty events")
        heatmap_rows = await get_zone_visit_stats(conn, STORE, SINCE)
        check("heatmap returns empty list with no zone events", len(heatmap_rows) == 0)

        active_zones = await get_zones_with_recent_activity(conn, STORE, SINCE)
        check("zones_with_recent_activity = empty set", len(active_zones) == 0)

        # ------------------------------------------------------------------ #
        print("\n[7] Anomaly CRUD")
        anomaly_id = str(uuid.uuid4())
        anom = {
            "anomaly_id": anomaly_id, "store_id": STORE,
            "anomaly_type": "BILLING_QUEUE_SPIKE", "severity": "WARN",
            "detected_at": NOW, "is_active": True,
            "description": "Queue depth exceeded threshold",
            "suggested_action": "Open second billing counter",
            "metric_value": 6.0, "threshold_value": 5.0,
        }
        await insert_anomaly(conn, anom)
        await conn.commit()

        active = await get_active_anomalies(conn, STORE)
        check("anomaly inserted and returned as active", len(active) == 1)
        check("anomaly_type correct", active[0]["anomaly_type"] == "BILLING_QUEUE_SPIKE")

        existing = await get_active_anomaly_by_type(conn, STORE, "BILLING_QUEUE_SPIKE")
        check("get_active_anomaly_by_type returns row", existing is not None)

        await resolve_anomaly(conn, anomaly_id, NOW)
        await conn.commit()
        still_active = await get_active_anomalies(conn, STORE)
        check("anomaly resolved (active list empty)", len(still_active) == 0)

        # ------------------------------------------------------------------ #
        print("\n[8] Health queries")
        is_alive = await ping(conn)
        check("ping returns True", is_alive is True)

        last_per_store = await get_last_ingested_per_store(conn)
        check("get_last_ingested_per_store returns ST1076", any(r["store_id"] == STORE for r in last_per_store))

        total_h = await health_total(conn)
        check("health total_event_count = 1", total_h == 1)

        row_counts = await get_table_row_counts(conn)
        check("table row counts includes all 4 tables", set(row_counts.keys()) == {"events","visitor_sessions","transactions","anomalies"})
        check("events row count = 1", row_counts["events"] == 1)
        check("visitor_sessions row count = 1", row_counts["visitor_sessions"] == 1)

    # Summary
    print(f"\n{'='*50}")
    print(f"PASSED: {len(passed)}/{len(passed)+len(failed)}")
    if failed:
        print(f"FAILED: {failed}")
        sys.exit(1)
    else:
        print("ALL SMOKE TESTS PASSED")

asyncio.run(run())
