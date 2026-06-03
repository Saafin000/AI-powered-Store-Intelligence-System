"""
SQL access layer for the ``events`` table.

All functions accept an ``aiosqlite.Connection`` as their first argument.
No business logic lives here — only parameterised SQL execution and
result mapping.

Column order in INSERT matches CREATE TABLE in schema.py exactly.
"""

from __future__ import annotations

from typing import Any, Optional, Sequence

import aiosqlite


async def insert_event(conn: aiosqlite.Connection, event: dict[str, Any]) -> None:
    """
    Insert a single event row into the ``events`` table.

    Uses INSERT OR IGNORE so duplicate ``event_id`` values are silently
    skipped — this is the idempotency guarantee for the ingest endpoint.

    Args:
        conn:  Open aiosqlite connection.
        event: Dict whose keys match ``events`` column names exactly.
               Missing optional columns default to NULL.
    """
    await conn.execute(
        """
        INSERT OR IGNORE INTO events (
            event_id, store_id, camera_id, visitor_id,
            event_type, timestamp, ingested_at,
            zone_id, zone_name, zone_type,
            dwell_ms, queue_depth, queue_position,
            is_staff, confidence,
            gender_pred, age_pred, age_bucket, is_face_hidden,
            group_id, group_size,
            session_seq,
            zone_hotspot_x, zone_hotspot_y, is_revenue_zone, sku_zone,
            queue_join_timestamp, wait_seconds,
            prior_session_id, is_late_arrival
        ) VALUES (
            :event_id, :store_id, :camera_id, :visitor_id,
            :event_type, :timestamp, :ingested_at,
            :zone_id, :zone_name, :zone_type,
            :dwell_ms, :queue_depth, :queue_position,
            :is_staff, :confidence,
            :gender_pred, :age_pred, :age_bucket, :is_face_hidden,
            :group_id, :group_size,
            :session_seq,
            :zone_hotspot_x, :zone_hotspot_y, :is_revenue_zone, :sku_zone,
            :queue_join_timestamp, :wait_seconds,
            :prior_session_id, :is_late_arrival
        )
        """,
        {
            "event_id":            event.get("event_id"),
            "store_id":            event.get("store_id"),
            "camera_id":           event.get("camera_id"),
            "visitor_id":          event.get("visitor_id"),
            "event_type":          event.get("event_type"),
            "timestamp":           event.get("timestamp"),
            "ingested_at":         event.get("ingested_at"),
            "zone_id":             event.get("zone_id"),
            "zone_name":           event.get("zone_name"),
            "zone_type":           event.get("zone_type"),
            "dwell_ms":            event.get("dwell_ms", 0),
            "queue_depth":         event.get("queue_depth"),
            "queue_position":      event.get("queue_position"),
            "is_staff":            int(event.get("is_staff", False)),
            "confidence":          event.get("confidence"),
            "gender_pred":         event.get("gender_pred"),
            "age_pred":            event.get("age_pred"),
            "age_bucket":          event.get("age_bucket"),
            "is_face_hidden":      int(event.get("is_face_hidden", False)),
            "group_id":            event.get("group_id"),
            "group_size":          event.get("group_size"),
            "session_seq":         event.get("session_seq", 0),
            "zone_hotspot_x":      event.get("zone_hotspot_x"),
            "zone_hotspot_y":      event.get("zone_hotspot_y"),
            "is_revenue_zone":     int(event.get("is_revenue_zone", False)),
            "sku_zone":            event.get("sku_zone"),
            "queue_join_timestamp":event.get("queue_join_timestamp"),
            "wait_seconds":        event.get("wait_seconds"),
            "prior_session_id":    event.get("prior_session_id"),
            "is_late_arrival":     int(event.get("is_late_arrival", False)),
        },
    )


async def insert_events_batch(
    conn: aiosqlite.Connection,
    events: list[dict[str, Any]],
) -> None:
    """
    Insert a list of event dicts in a single transaction block.

    Each event uses INSERT OR IGNORE — duplicates are skipped silently.
    The caller is responsible for wrapping this in a ``transaction()``
    context if atomic commit behaviour is required.

    Args:
        conn:   Open aiosqlite connection.
        events: List of event dicts (same format as ``insert_event``).
    """
    for event in events:
        await insert_event(conn, event)


async def get_existing_event_ids(
    conn: aiosqlite.Connection,
    event_ids: Sequence[str],
) -> set[str]:
    """
    Return the subset of ``event_ids`` that already exist in the DB.

    Used by the ingest service to separate new events from duplicates
    before attempting INSERT, enabling accurate duplicate counting in
    the ingest response.

    Args:
        conn:      Open aiosqlite connection.
        event_ids: Sequence of UUID strings to check.

    Returns:
        Set of event_id strings that are already stored.
    """
    if not event_ids:
        return set()

    placeholders = ",".join("?" * len(event_ids))
    cursor = await conn.execute(
        f"SELECT event_id FROM events WHERE event_id IN ({placeholders});",
        list(event_ids),
    )
    rows = await cursor.fetchall()
    return {row[0] for row in rows}


async def get_event_by_id(
    conn: aiosqlite.Connection,
    event_id: str,
) -> Optional[aiosqlite.Row]:
    """
    Fetch a single event row by its primary key.

    Args:
        conn:     Open aiosqlite connection.
        event_id: UUID string.

    Returns:
        aiosqlite.Row if found, None otherwise.
    """
    cursor = await conn.execute(
        "SELECT * FROM events WHERE event_id = ?;",
        (event_id,),
    )
    return await cursor.fetchone()


async def get_latest_event_timestamp_per_store(
    conn: aiosqlite.Connection,
) -> dict[str, str]:
    """
    Return the most recent ``ingested_at`` timestamp for every store.

    Used by the health endpoint to compute feed staleness.

    Returns:
        Dict mapping store_id → latest ingested_at ISO-8601 string.
        Stores with no events are not included.
    """
    cursor = await conn.execute(
        """
        SELECT store_id, MAX(ingested_at) AS last_ingested
        FROM events
        GROUP BY store_id;
        """
    )
    rows = await cursor.fetchall()
    return {row["store_id"]: row["last_ingested"] for row in rows}


async def get_total_event_count(conn: aiosqlite.Connection) -> int:
    """
    Return the total number of rows in the ``events`` table.

    Used by the health endpoint for the ``total_events_ingested`` field.

    Args:
        conn: Open aiosqlite connection.

    Returns:
        Integer row count.
    """
    cursor = await conn.execute("SELECT COUNT(*) FROM events;")
    row = await cursor.fetchone()
    return row[0] if row else 0


async def get_events_for_store_window(
    conn: aiosqlite.Connection,
    store_id: str,
    since_timestamp: str,
    until_timestamp: Optional[str] = None,
    event_types: Optional[list[str]] = None,
    exclude_staff: bool = True,
) -> list[aiosqlite.Row]:
    """
    Fetch events for a store within a time window, with optional filters.

    Args:
        conn:            Open aiosqlite connection.
        store_id:        Store to filter on.
        since_timestamp: ISO-8601 lower bound (inclusive).
        until_timestamp: ISO-8601 upper bound (inclusive). Defaults to now.
        event_types:     If given, only return events of these types.
        exclude_staff:   If True (default), exclude is_staff=1 events.

    Returns:
        List of aiosqlite.Row objects.
    """
    conditions = ["store_id = ?", "timestamp >= ?"]
    params: list[Any] = [store_id, since_timestamp]

    if until_timestamp:
        conditions.append("timestamp <= ?")
        params.append(until_timestamp)

    if exclude_staff:
        conditions.append("is_staff = 0")

    if event_types:
        placeholders = ",".join("?" * len(event_types))
        conditions.append(f"event_type IN ({placeholders})")
        params.extend(event_types)

    where = " AND ".join(conditions)
    cursor = await conn.execute(
        f"SELECT * FROM events WHERE {where} ORDER BY timestamp ASC;",
        params,
    )
    return await cursor.fetchall()


async def get_billing_events_for_visitor(
    conn: aiosqlite.Connection,
    visitor_id: str,
    store_id: str,
) -> list[aiosqlite.Row]:
    """
    Return all billing-zone events for a specific visitor in a store.

    Used by the POS correlation service to find billing entry times.

    Args:
        conn:       Open aiosqlite connection.
        visitor_id: Visitor token to look up.
        store_id:   Store to scope the query.

    Returns:
        List of BILLING_QUEUE_JOIN rows ordered by timestamp.
    """
    cursor = await conn.execute(
        """
        SELECT * FROM events
        WHERE store_id = ?
          AND visitor_id = ?
          AND event_type = 'BILLING_QUEUE_JOIN'
        ORDER BY timestamp ASC;
        """,
        (store_id, visitor_id),
    )
    return await cursor.fetchall()
