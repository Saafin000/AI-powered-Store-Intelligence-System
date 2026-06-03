"""
SQL access layer for health-check queries.

These queries are intentionally lightweight — the health endpoint must
respond quickly even under load.  All queries avoid full table scans
by relying on the indexes created in schema.py.
"""

from __future__ import annotations

import aiosqlite


async def get_last_ingested_per_store(
    conn: aiosqlite.Connection,
) -> list[aiosqlite.Row]:
    """
    Return the most recent ``ingested_at`` timestamp for every store.

    Uses the ``idx_events_ingested`` index on ``(store_id, ingested_at)``.

    Args:
        conn: Open aiosqlite connection.

    Returns:
        List of rows with columns: store_id, last_ingested_at.
        Stores with no events are not included.
    """
    cursor = await conn.execute(
        """
        SELECT
            store_id,
            MAX(ingested_at) AS last_ingested_at
        FROM events
        GROUP BY store_id;
        """
    )
    return await cursor.fetchall()


async def get_total_event_count(conn: aiosqlite.Connection) -> int:
    """
    Return the total lifetime count of events stored in the DB.

    Args:
        conn: Open aiosqlite connection.

    Returns:
        Integer row count of the events table.
    """
    cursor = await conn.execute("SELECT COUNT(*) FROM events;")
    row = await cursor.fetchone()
    return row[0] if row else 0


async def ping(conn: aiosqlite.Connection) -> bool:
    """
    Execute a no-op query to verify the database connection is alive.

    Args:
        conn: Open aiosqlite connection.

    Returns:
        True if the query succeeds, False on any exception.
    """
    try:
        await conn.execute("SELECT 1;")
        return True
    except Exception:  # noqa: BLE001
        return False


async def get_table_row_counts(conn: aiosqlite.Connection) -> dict[str, int]:
    """
    Return row counts for all four application tables.

    Used in the health endpoint extended diagnostics and in tests to
    verify that schema initialisation created all expected tables.

    Args:
        conn: Open aiosqlite connection.

    Returns:
        Dict mapping table_name → row_count.
    """
    tables = ["events", "visitor_sessions", "transactions", "anomalies"]
    counts: dict[str, int] = {}
    for table in tables:
        cursor = await conn.execute(f"SELECT COUNT(*) FROM {table};")
        row = await cursor.fetchone()
        counts[table] = row[0] if row else 0
    return counts
