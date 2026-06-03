"""
SQL access layer for metric aggregation queries.

All queries support a ``since_timestamp`` / ``until_timestamp`` window
so the same functions serve ``today``, ``last_hour``, and ``last_30min``
window modes requested by the metrics endpoint.

Staff events are always excluded from customer metrics.
Zero-visitor stores return 0, never NULL — guarded via COALESCE.
"""

from __future__ import annotations

from typing import Optional

import aiosqlite


async def get_unique_visitor_count(
    conn: aiosqlite.Connection,
    store_id: str,
    since_timestamp: str,
    until_timestamp: Optional[str] = None,
) -> int:
    """
    Count unique customer sessions that started in the time window.

    Re-entries (``is_reentry=1``) are excluded so a visitor who left and
    returned is counted once.  Staff are excluded.

    Args:
        conn:            Open aiosqlite connection.
        store_id:        Store to query.
        since_timestamp: ISO-8601 lower bound (inclusive).
        until_timestamp: ISO-8601 upper bound (inclusive, optional).

    Returns:
        Integer count of unique customer sessions.
    """
    params: list = [store_id, since_timestamp]
    until_clause = ""
    if until_timestamp:
        until_clause = "AND entry_time <= ?"
        params.append(until_timestamp)

    cursor = await conn.execute(
        f"""
        SELECT COUNT(*) FROM visitor_sessions
        WHERE store_id    = ?
          AND is_staff    = 0
          AND is_reentry  = 0
          AND entry_time >= ?
          {until_clause};
        """,
        params,
    )
    row = await cursor.fetchone()
    return row[0] if row else 0


async def get_conversion_stats(
    conn: aiosqlite.Connection,
    store_id: str,
    since_timestamp: str,
    until_timestamp: Optional[str] = None,
) -> dict:
    """
    Return conversion count and rate for the time window.

    Args:
        conn:            Open aiosqlite connection.
        store_id:        Store to query.
        since_timestamp: ISO-8601 lower bound (inclusive).
        until_timestamp: ISO-8601 upper bound (inclusive, optional).

    Returns:
        Dict with keys:
          - ``converted_count``: int
          - ``total_sessions``:  int
          - ``conversion_rate``: float (0.0–100.0)
    """
    params: list = [store_id, since_timestamp]
    until_clause = ""
    if until_timestamp:
        until_clause = "AND entry_time <= ?"
        params.append(until_timestamp)

    cursor = await conn.execute(
        f"""
        SELECT
            COALESCE(SUM(converted), 0)  AS converted_count,
            COUNT(*)                      AS total_sessions
        FROM visitor_sessions
        WHERE store_id   = ?
          AND is_staff   = 0
          AND is_reentry = 0
          AND entry_time >= ?
          {until_clause};
        """,
        params,
    )
    row = await cursor.fetchone()
    converted = row["converted_count"] if row else 0
    total = row["total_sessions"] if row else 0
    rate = round((converted / total * 100.0), 2) if total > 0 else 0.0
    return {
        "converted_count": converted,
        "total_sessions": total,
        "conversion_rate": rate,
    }


async def get_avg_dwell_overall(
    conn: aiosqlite.Connection,
    store_id: str,
    since_timestamp: str,
    until_timestamp: Optional[str] = None,
) -> float:
    """
    Return average dwell time in seconds across all zones for the window.

    Only ZONE_DWELL events are used (each represents 30s of continued
    presence).  Staff excluded.

    Args:
        conn:            Open aiosqlite connection.
        store_id:        Store to query.
        since_timestamp: ISO-8601 lower bound (inclusive).
        until_timestamp: ISO-8601 upper bound (inclusive, optional).

    Returns:
        Float average dwell seconds (0.0 when no dwell events exist).
    """
    params: list = [store_id, since_timestamp]
    until_clause = ""
    if until_timestamp:
        until_clause = "AND timestamp <= ?"
        params.append(until_timestamp)

    cursor = await conn.execute(
        f"""
        SELECT COALESCE(AVG(dwell_ms) / 1000.0, 0.0) AS avg_dwell_seconds
        FROM events
        WHERE store_id   = ?
          AND is_staff   = 0
          AND event_type = 'ZONE_DWELL'
          AND timestamp >= ?
          {until_clause};
        """,
        params,
    )
    row = await cursor.fetchone()
    return round(row[0] if row else 0.0, 2)


async def get_dwell_by_zone(
    conn: aiosqlite.Connection,
    store_id: str,
    since_timestamp: str,
    until_timestamp: Optional[str] = None,
) -> list[aiosqlite.Row]:
    """
    Return per-zone dwell statistics for the time window.

    Aggregates ZONE_DWELL events by zone_id.  Staff excluded.

    Args:
        conn:            Open aiosqlite connection.
        store_id:        Store to query.
        since_timestamp: ISO-8601 lower bound (inclusive).
        until_timestamp: ISO-8601 upper bound (inclusive, optional).

    Returns:
        List of rows with columns:
        zone_id, zone_name, zone_type, avg_dwell_seconds, visit_count.
    """
    params: list = [store_id, since_timestamp]
    until_clause = ""
    if until_timestamp:
        until_clause = "AND timestamp <= ?"
        params.append(until_timestamp)

    cursor = await conn.execute(
        f"""
        SELECT
            zone_id,
            zone_name,
            zone_type,
            ROUND(AVG(dwell_ms) / 1000.0, 2) AS avg_dwell_seconds,
            COUNT(*)                           AS visit_count
        FROM events
        WHERE store_id   = ?
          AND is_staff   = 0
          AND event_type = 'ZONE_DWELL'
          AND zone_id IS NOT NULL
          AND timestamp >= ?
          {until_clause}
        GROUP BY zone_id, zone_name, zone_type
        ORDER BY visit_count DESC;
        """,
        params,
    )
    return await cursor.fetchall()


async def get_current_queue_depth(
    conn: aiosqlite.Connection,
    store_id: str,
    since_timestamp: str,
) -> int:
    """
    Compute live queue depth at the billing counter.

    Joins minus exits/abandons since ``since_timestamp``.  Clamped to 0
    to handle data gaps where exits outnumber recorded joins.

    Args:
        conn:            Open aiosqlite connection.
        store_id:        Store to query.
        since_timestamp: ISO-8601 lower bound for the queue window.

    Returns:
        Integer queue depth (≥ 0).
    """
    cursor = await conn.execute(
        """
        SELECT
            COALESCE(SUM(CASE WHEN event_type = 'BILLING_QUEUE_JOIN'    THEN 1 ELSE 0 END), 0)
          - COALESCE(SUM(CASE WHEN event_type IN ('EXIT', 'BILLING_QUEUE_ABANDON') THEN 1 ELSE 0 END), 0)
            AS raw_depth
        FROM events
        WHERE store_id   = ?
          AND zone_type  = 'BILLING'
          AND timestamp >= ?;
        """,
        (store_id, since_timestamp),
    )
    row = await cursor.fetchone()
    depth = row[0] if row and row[0] is not None else 0
    return max(0, depth)


async def get_abandonment_stats(
    conn: aiosqlite.Connection,
    store_id: str,
    since_timestamp: str,
    until_timestamp: Optional[str] = None,
) -> dict:
    """
    Return billing queue abandonment count and rate for the window.

    Args:
        conn:            Open aiosqlite connection.
        store_id:        Store to query.
        since_timestamp: ISO-8601 lower bound (inclusive).
        until_timestamp: ISO-8601 upper bound (inclusive, optional).

    Returns:
        Dict with keys:
          - ``abandoned_count``:  int
          - ``joined_count``:     int
          - ``abandonment_rate``: float (0.0–100.0)
    """
    params: list = [store_id, since_timestamp]
    until_clause = ""
    if until_timestamp:
        until_clause = "AND timestamp <= ?"
        params.append(until_timestamp)

    cursor = await conn.execute(
        f"""
        SELECT
            COALESCE(SUM(CASE WHEN event_type = 'BILLING_QUEUE_ABANDON' THEN 1 ELSE 0 END), 0) AS abandoned_count,
            COALESCE(SUM(CASE WHEN event_type = 'BILLING_QUEUE_JOIN'    THEN 1 ELSE 0 END), 0) AS joined_count
        FROM events
        WHERE store_id   = ?
          AND is_staff   = 0
          AND timestamp >= ?
          {until_clause};
        """,
        params,
    )
    row = await cursor.fetchone()
    abandoned = row["abandoned_count"] if row else 0
    joined = row["joined_count"] if row else 0
    rate = round((abandoned / joined * 100.0), 2) if joined > 0 else 0.0
    return {
        "abandoned_count": abandoned,
        "joined_count": joined,
        "abandonment_rate": rate,
    }


async def get_session_count_for_window(
    conn: aiosqlite.Connection,
    store_id: str,
    since_timestamp: str,
    until_timestamp: Optional[str] = None,
) -> int:
    """
    Count total customer sessions (including re-entries) in the window.

    Used for the ``data_confidence`` LOW threshold check (< 20 sessions).

    Args:
        conn:            Open aiosqlite connection.
        store_id:        Store to query.
        since_timestamp: ISO-8601 lower bound (inclusive).
        until_timestamp: ISO-8601 upper bound (inclusive, optional).

    Returns:
        Integer session count.
    """
    params: list = [store_id, since_timestamp]
    until_clause = ""
    if until_timestamp:
        until_clause = "AND entry_time <= ?"
        params.append(until_timestamp)

    cursor = await conn.execute(
        f"""
        SELECT COUNT(*) FROM visitor_sessions
        WHERE store_id   = ?
          AND is_staff   = 0
          AND entry_time >= ?
          {until_clause};
        """,
        params,
    )
    row = await cursor.fetchone()
    return row[0] if row else 0
