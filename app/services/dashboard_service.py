"""
Dashboard service — assembles lightweight snapshots for the WebSocket
and health endpoints.

Responsibilities
----------------
- Build the MetricsUpdateMessage pushed to WebSocket subscribers after
  each ingest.
- Build the HeartbeatMessage sent every 30 seconds when no new events
  arrive.
- Build the HealthResponse for GET /health.
- Compute per-store feed status (LIVE / STALE / NO_DATA).

No SQL is written here.  All DB access goes through:
- app.database.queries.health
- app.database.queries.anomalies  (active anomaly count for WS snapshot)
- app.database.queries.metrics    (queue depth, conversion for WS snapshot)
- app.database.queries.sessions   (active visitor count for WS snapshot)

Dependencies
------------
- app.database.queries.health
- app.database.queries.anomalies
- app.database.queries.metrics
- app.database.queries.sessions
- app.models.health      (HealthResponse, DatabaseHealth, StoreHealthItem)
- app.models.websocket   (MetricsUpdateMessage, HeartbeatMessage)
- app.config             (version, stale thresholds)
"""

from __future__ import annotations

import logging
import time
from datetime import datetime, timezone
from typing import Optional

import aiosqlite

from app.config import settings
from app.database.connection import ping_db
from app.database.queries import anomalies as anomalies_q
from app.database.queries import health as health_q
from app.database.queries import metrics as metrics_q
from app.database.queries import sessions as sessions_q
from app.models.health import DatabaseHealth, HealthResponse, StoreHealthItem
from app.models.websocket import HeartbeatMessage, MetricsUpdateMessage

logger = logging.getLogger(__name__)

# Process start time for uptime calculation
_PROCESS_START: float = time.monotonic()


def _now_iso() -> str:
    """Return current UTC time as ISO-8601 string."""
    return datetime.now(timezone.utc).isoformat()


def _feed_status(
    last_ingested_at: Optional[str],
) -> tuple[str, Optional[float]]:
    """
    Compute feed status and minutes-since-last from a last ingested timestamp.

    Args:
        last_ingested_at: ISO-8601 UTC string or None (no events ever).

    Returns:
        Tuple of (feed_status, minutes_since_last).
        feed_status is ``"LIVE"``, ``"STALE"``, or ``"NO_DATA"``.
        minutes_since_last is None when no events have been received.
    """
    if last_ingested_at is None:
        return "NO_DATA", None

    try:
        last_dt = datetime.fromisoformat(last_ingested_at.replace("Z", "+00:00"))
        minutes = (datetime.now(timezone.utc) - last_dt).total_seconds() / 60.0
    except (ValueError, TypeError):
        return "NO_DATA", None

    warn_min = settings.STALE_FEED_WARN_MINUTES
    status = "STALE" if minutes >= warn_min else "LIVE"
    return status, round(minutes, 2)


# ---------------------------------------------------------------------------#
# WebSocket snapshot builders
# ---------------------------------------------------------------------------#

async def build_metrics_update(
    conn: aiosqlite.Connection,
    store_id: str,
) -> MetricsUpdateMessage:
    """
    Build a lightweight metrics snapshot for WebSocket push.

    Reads the minimum necessary metrics for a real-time update.
    Full detail remains available via the REST ``/metrics`` endpoint.

    Args:
        conn:     Open aiosqlite connection.
        store_id: Store to snapshot.

    Returns:
        ``MetricsUpdateMessage`` ready to be serialised and sent.
    """
    now = _now_iso()
    since_30min = (
        datetime.now(timezone.utc)
        .replace(second=0, microsecond=0)
        .__class__
    )
    # Use a simple 30-minute rolling window for the WS snapshot
    from datetime import timedelta
    since = (datetime.now(timezone.utc) - timedelta(minutes=30)).isoformat()

    unique_visitors = await metrics_q.get_unique_visitor_count(conn, store_id, since)
    active_visitors = await sessions_q.get_active_visitor_count(conn, store_id)
    conv_stats = await metrics_q.get_conversion_stats(conn, store_id, since)
    queue_depth = await metrics_q.get_current_queue_depth(conn, store_id, since)
    abandon_stats = await metrics_q.get_abandonment_stats(conn, store_id, since)
    active_rows = await anomalies_q.get_active_anomalies(conn, store_id)

    anomaly_types = list({row["anomaly_type"] for row in active_rows})

    return MetricsUpdateMessage(
        type="METRICS_UPDATE",
        store_id=store_id,
        timestamp=now,
        unique_visitors=unique_visitors,
        active_visitors=active_visitors,
        conversion_rate=conv_stats["conversion_rate"],
        queue_depth=queue_depth,
        abandonment_rate=abandon_stats["abandonment_rate"],
        active_anomalies=len(active_rows),
        anomaly_types=anomaly_types,
    )


async def build_heartbeat(
    conn: aiosqlite.Connection,
    store_id: str,
) -> HeartbeatMessage:
    """
    Build a heartbeat message for a WebSocket subscriber.

    Reads only the last ingested timestamp — no heavy queries.

    Args:
        conn:     Open aiosqlite connection.
        store_id: Store being monitored.

    Returns:
        ``HeartbeatMessage`` ready to be serialised and sent.
    """
    rows = await health_q.get_last_ingested_per_store(conn)
    last_map = {r["store_id"]: r["last_ingested_at"] for r in rows}
    last_ts = last_map.get(store_id)
    feed_status, _ = _feed_status(last_ts)

    return HeartbeatMessage(
        type="HEARTBEAT",
        store_id=store_id,
        timestamp=_now_iso(),
        status=feed_status,
    )


# ---------------------------------------------------------------------------#
# Health response builder
# ---------------------------------------------------------------------------#

async def build_health_response(
    known_store_ids: list[str],
    trace_id: str = "",
) -> HealthResponse:
    """
    Build the full HealthResponse for GET /health.

    Always returns a populated response even when the DB is unavailable.
    DB unavailability results in ``status="unhealthy"`` with empty ``stores``.

    Args:
        known_store_ids: List of store IDs from ``config/stores.json``.
                         Used to include stores with no events in the list.
        trace_id:        Request trace ID.

    Returns:
        Populated ``HealthResponse`` Pydantic model.
    """
    timestamp = _now_iso()
    uptime = int(time.monotonic() - _PROCESS_START)

    # DB ping — always attempt, never raise
    is_connected, latency_ms = await ping_db()

    db_health = DatabaseHealth(
        status="connected" if is_connected else "unavailable",
        response_ms=latency_ms,
        error=None if is_connected else "Database connection unavailable.",
    )

    if not is_connected:
        return HealthResponse(
            status="unhealthy",
            timestamp=timestamp,
            version=settings.APP_VERSION,
            uptime_seconds=uptime,
            database=db_health,
            stores=[],
            total_events_ingested=0,
            trace_id=trace_id,
        )

    # DB is up — gather per-store feed status
    try:
        from app.database.connection import get_db_connection
        conn = get_db_connection()

        rows = await health_q.get_last_ingested_per_store(conn)
        last_map = {r["store_id"]: r["last_ingested_at"] for r in rows}
        total_events = await health_q.get_total_event_count(conn)
    except Exception as exc:  # noqa: BLE001
        logger.error("Health query failed: %s", exc)
        return HealthResponse(
            status="unhealthy",
            timestamp=timestamp,
            version=settings.APP_VERSION,
            uptime_seconds=uptime,
            database=DatabaseHealth(
                status="unavailable",
                response_ms=0.0,
                error=str(exc),
            ),
            stores=[],
            total_events_ingested=0,
            trace_id=trace_id,
        )

    store_items: list[StoreHealthItem] = []
    any_stale = False

    for sid in known_store_ids:
        last_ts = last_map.get(sid)
        status, minutes = _feed_status(last_ts)

        if status in ("STALE", "NO_DATA"):
            any_stale = True

        store_items.append(
            StoreHealthItem(
                store_id=sid,
                last_event_at=last_ts,
                minutes_since_last=minutes,
                feed_status=status,
            )
        )

    overall = "degraded" if any_stale else "healthy"

    return HealthResponse(
        status=overall,
        timestamp=timestamp,
        version=settings.APP_VERSION,
        uptime_seconds=uptime,
        database=db_health,
        stores=store_items,
        total_events_ingested=total_events,
        trace_id=trace_id,
    )
