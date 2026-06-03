"""
SQL access layer for the ``anomalies`` table.

The anomaly service writes new anomaly rows when conditions are detected
and updates ``is_active`` / ``resolved_at`` when conditions clear.
The anomalies endpoint reads active (and optionally resolved) rows.
"""

from __future__ import annotations

from typing import Any, Optional

import aiosqlite


async def insert_anomaly(
    conn: aiosqlite.Connection,
    anomaly: dict[str, Any],
) -> None:
    """
    Insert a new anomaly record.

    Uses INSERT OR IGNORE so duplicate ``anomaly_id`` values are skipped.

    Args:
        conn:    Open aiosqlite connection.
        anomaly: Dict with column values matching the ``anomalies`` table.
    """
    await conn.execute(
        """
        INSERT OR IGNORE INTO anomalies (
            anomaly_id, store_id, anomaly_type, severity,
            detected_at, resolved_at, is_active,
            zone_id, zone_name,
            metric_value, threshold_value,
            description, suggested_action
        ) VALUES (
            :anomaly_id, :store_id, :anomaly_type, :severity,
            :detected_at, :resolved_at, :is_active,
            :zone_id, :zone_name,
            :metric_value, :threshold_value,
            :description, :suggested_action
        )
        """,
        {
            "anomaly_id":       anomaly["anomaly_id"],
            "store_id":         anomaly["store_id"],
            "anomaly_type":     anomaly["anomaly_type"],
            "severity":         anomaly["severity"],
            "detected_at":      anomaly["detected_at"],
            "resolved_at":      anomaly.get("resolved_at"),
            "is_active":        int(anomaly.get("is_active", True)),
            "zone_id":          anomaly.get("zone_id"),
            "zone_name":        anomaly.get("zone_name"),
            "metric_value":     anomaly.get("metric_value"),
            "threshold_value":  anomaly.get("threshold_value"),
            "description":      anomaly["description"],
            "suggested_action": anomaly["suggested_action"],
        },
    )


async def resolve_anomaly(
    conn: aiosqlite.Connection,
    anomaly_id: str,
    resolved_at: str,
) -> None:
    """
    Mark an anomaly as resolved.

    Sets ``is_active=0`` and ``resolved_at`` on the row.

    Args:
        conn:        Open aiosqlite connection.
        anomaly_id:  UUID of the anomaly to resolve.
        resolved_at: ISO-8601 UTC timestamp when the condition cleared.
    """
    await conn.execute(
        """
        UPDATE anomalies
        SET is_active   = 0,
            resolved_at = ?
        WHERE anomaly_id = ?;
        """,
        (resolved_at, anomaly_id),
    )


async def resolve_anomalies_by_type(
    conn: aiosqlite.Connection,
    store_id: str,
    anomaly_type: str,
    resolved_at: str,
) -> None:
    """
    Resolve all active anomalies of a given type for a store.

    Used when the anomaly condition clears (e.g. queue depth drops below
    threshold) to close all matching active rows in one call.

    Args:
        conn:         Open aiosqlite connection.
        store_id:     Store scope.
        anomaly_type: e.g. ``'BILLING_QUEUE_SPIKE'``.
        resolved_at:  ISO-8601 UTC timestamp when the condition cleared.
    """
    await conn.execute(
        """
        UPDATE anomalies
        SET is_active   = 0,
            resolved_at = ?
        WHERE store_id    = ?
          AND anomaly_type = ?
          AND is_active   = 1;
        """,
        (resolved_at, store_id, anomaly_type),
    )


async def get_active_anomalies(
    conn: aiosqlite.Connection,
    store_id: str,
) -> list[aiosqlite.Row]:
    """
    Return all currently active anomalies for a store.

    Ordered by severity (CRITICAL first) then detected_at descending.

    Args:
        conn:     Open aiosqlite connection.
        store_id: Store to query.

    Returns:
        List of aiosqlite.Row objects.
    """
    cursor = await conn.execute(
        """
        SELECT * FROM anomalies
        WHERE store_id = ?
          AND is_active = 1
        ORDER BY
            CASE severity
                WHEN 'CRITICAL' THEN 1
                WHEN 'WARN'     THEN 2
                WHEN 'INFO'     THEN 3
                ELSE 4
            END ASC,
            detected_at DESC;
        """,
        (store_id,),
    )
    return await cursor.fetchall()


async def get_recent_resolved_anomalies(
    conn: aiosqlite.Connection,
    store_id: str,
    since_timestamp: str,
    limit: int = 50,
) -> list[aiosqlite.Row]:
    """
    Return resolved anomalies for a store within the last N hours.

    Used when ``include_resolved=true`` is passed to the anomalies endpoint.

    Args:
        conn:            Open aiosqlite connection.
        store_id:        Store to query.
        since_timestamp: ISO-8601 lower bound on ``resolved_at``.
        limit:           Maximum rows to return (default 50).

    Returns:
        List of aiosqlite.Row objects ordered by resolved_at descending.
    """
    cursor = await conn.execute(
        """
        SELECT * FROM anomalies
        WHERE store_id   = ?
          AND is_active  = 0
          AND resolved_at >= ?
        ORDER BY resolved_at DESC
        LIMIT ?;
        """,
        (store_id, since_timestamp, limit),
    )
    return await cursor.fetchall()


async def get_active_anomaly_by_type(
    conn: aiosqlite.Connection,
    store_id: str,
    anomaly_type: str,
    zone_id: Optional[str] = None,
) -> Optional[aiosqlite.Row]:
    """
    Return the active anomaly row for a given type (and optional zone).

    Used by the anomaly service to check if an anomaly is already open
    before inserting a new one (dedup guard).

    Args:
        conn:         Open aiosqlite connection.
        store_id:     Store scope.
        anomaly_type: Anomaly type string.
        zone_id:      Zone scope for DEAD_ZONE anomalies; None for store-level.

    Returns:
        aiosqlite.Row or None.
    """
    if zone_id is not None:
        cursor = await conn.execute(
            """
            SELECT * FROM anomalies
            WHERE store_id    = ?
              AND anomaly_type = ?
              AND zone_id     = ?
              AND is_active   = 1
            LIMIT 1;
            """,
            (store_id, anomaly_type, zone_id),
        )
    else:
        cursor = await conn.execute(
            """
            SELECT * FROM anomalies
            WHERE store_id    = ?
              AND anomaly_type = ?
              AND zone_id IS NULL
              AND is_active   = 1
            LIMIT 1;
            """,
            (store_id, anomaly_type),
        )
    return await cursor.fetchone()


async def get_conversion_rolling_average(
    conn: aiosqlite.Connection,
    store_id: str,
    since_timestamp: str,
    until_timestamp: str,
) -> Optional[float]:
    """
    Compute average conversion rate over a rolling time window.

    Used by the CONVERSION_DROP anomaly check to compare today's rate
    against the 7-day historical average.

    Args:
        conn:            Open aiosqlite connection.
        store_id:        Store scope.
        since_timestamp: Start of the rolling window (ISO-8601).
        until_timestamp: End of the rolling window (ISO-8601).

    Returns:
        Float average conversion rate (0.0–100.0), or None if no data.
    """
    cursor = await conn.execute(
        """
        SELECT
            CASE
                WHEN COUNT(*) = 0 THEN NULL
                ELSE ROUND(AVG(CAST(converted AS FLOAT)) * 100.0, 2)
            END AS rolling_avg
        FROM visitor_sessions
        WHERE store_id   = ?
          AND is_staff   = 0
          AND is_reentry = 0
          AND entry_time >= ?
          AND entry_time <= ?;
        """,
        (store_id, since_timestamp, until_timestamp),
    )
    row = await cursor.fetchone()
    return row[0] if row else None
