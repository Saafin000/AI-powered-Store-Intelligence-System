"""
SQL access layer for zone dwell aggregation (heatmap queries).

Queries return raw visit counts and average dwell times per zone.
Normalisation (0–100 scores) is computed in the heatmap service,
not here.
"""

from __future__ import annotations

from typing import Optional

import aiosqlite


async def get_zone_visit_stats(
    conn: aiosqlite.Connection,
    store_id: str,
    since_timestamp: str,
    until_timestamp: Optional[str] = None,
) -> list[aiosqlite.Row]:
    """
    Return visit count and average dwell per zone for the time window.

    Uses ZONE_ENTER events for visit counts and ZONE_DWELL events for
    average dwell times.  Both are joined on zone_id so zones with visits
    but no 30s+ dwell are still represented (avg_dwell_seconds = 0).

    Staff excluded.

    Args:
        conn:            Open aiosqlite connection.
        store_id:        Store to query.
        since_timestamp: ISO-8601 lower bound (inclusive).
        until_timestamp: ISO-8601 upper bound (inclusive, optional).

    Returns:
        List of rows with columns:
        zone_id, zone_name, zone_type, visit_count, avg_dwell_seconds.
    """
    params_enter: list = [store_id, since_timestamp]
    params_dwell: list = [store_id, since_timestamp]
    until_enter = ""
    until_dwell = ""

    if until_timestamp:
        until_enter = "AND timestamp <= ?"
        until_dwell = "AND timestamp <= ?"
        params_enter.append(until_timestamp)
        params_dwell.append(until_timestamp)

    # Build params for the combined query
    all_params = params_enter + params_dwell

    cursor = await conn.execute(
        f"""
        SELECT
            e.zone_id,
            e.zone_name,
            e.zone_type,
            COUNT(*)                                       AS visit_count,
            COALESCE(d.avg_dwell_seconds, 0.0)             AS avg_dwell_seconds
        FROM (
            SELECT zone_id, zone_name, zone_type
            FROM events
            WHERE store_id   = ?
              AND is_staff   = 0
              AND event_type = 'ZONE_ENTER'
              AND zone_id IS NOT NULL
              AND timestamp >= ?
              {until_enter}
        ) AS e
        LEFT JOIN (
            SELECT
                zone_id,
                ROUND(AVG(dwell_ms) / 1000.0, 2) AS avg_dwell_seconds
            FROM events
            WHERE store_id   = ?
              AND is_staff   = 0
              AND event_type = 'ZONE_DWELL'
              AND zone_id IS NOT NULL
              AND timestamp >= ?
              {until_dwell}
            GROUP BY zone_id
        ) AS d ON e.zone_id = d.zone_id
        GROUP BY e.zone_id, e.zone_name, e.zone_type, d.avg_dwell_seconds
        ORDER BY visit_count DESC;
        """,
        all_params,
    )
    return await cursor.fetchall()


async def get_zones_with_recent_activity(
    conn: aiosqlite.Connection,
    store_id: str,
    since_timestamp: str,
) -> set[str]:
    """
    Return the set of zone_ids that have had at least one ZONE_ENTER since
    ``since_timestamp``.

    Used by the anomaly service to detect dead zones (zones absent from
    this set have had no visits in the configured window).

    Args:
        conn:            Open aiosqlite connection.
        store_id:        Store to query.
        since_timestamp: ISO-8601 lower bound (inclusive, typically now - 30 min).

    Returns:
        Set of zone_id strings.
    """
    cursor = await conn.execute(
        """
        SELECT DISTINCT zone_id
        FROM events
        WHERE store_id   = ?
          AND is_staff   = 0
          AND event_type = 'ZONE_ENTER'
          AND zone_id IS NOT NULL
          AND timestamp >= ?;
        """,
        (store_id, since_timestamp),
    )
    rows = await cursor.fetchall()
    return {row[0] for row in rows}
