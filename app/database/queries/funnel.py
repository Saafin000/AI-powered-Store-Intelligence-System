"""
SQL access layer for funnel stage count queries.

All queries operate on the ``visitor_sessions`` table — the session is
the unit of measurement, not raw events.  Re-entries (``is_reentry=1``)
are excluded from all stages so a visitor is counted once.

Each function returns a single integer count for one funnel stage.
"""

from __future__ import annotations

from typing import Optional

import aiosqlite


async def get_funnel_entry_count(
    conn: aiosqlite.Connection,
    store_id: str,
    since_timestamp: str,
    until_timestamp: Optional[str] = None,
) -> int:
    """
    Count unique customer sessions that entered the store (Stage 1: ENTRY).

    Excludes re-entries and staff.

    Args:
        conn:            Open aiosqlite connection.
        store_id:        Store to query.
        since_timestamp: ISO-8601 lower bound on entry_time (inclusive).
        until_timestamp: ISO-8601 upper bound on entry_time (inclusive, optional).

    Returns:
        Integer count.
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
          AND is_reentry = 0
          AND entry_time >= ?
          {until_clause};
        """,
        params,
    )
    row = await cursor.fetchone()
    return row[0] if row else 0


async def get_funnel_zone_visit_count(
    conn: aiosqlite.Connection,
    store_id: str,
    since_timestamp: str,
    until_timestamp: Optional[str] = None,
) -> int:
    """
    Count sessions that reached at least one floor zone (Stage 2: ZONE_VISIT).

    Uses the ``reached_zone`` flag set by the session service on ZONE_ENTER.

    Args:
        conn:            Open aiosqlite connection.
        store_id:        Store to query.
        since_timestamp: ISO-8601 lower bound on entry_time (inclusive).
        until_timestamp: ISO-8601 upper bound on entry_time (inclusive, optional).

    Returns:
        Integer count.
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
          AND is_reentry = 0
          AND reached_zone = 1
          AND entry_time >= ?
          {until_clause};
        """,
        params,
    )
    row = await cursor.fetchone()
    return row[0] if row else 0


async def get_funnel_billing_count(
    conn: aiosqlite.Connection,
    store_id: str,
    since_timestamp: str,
    until_timestamp: Optional[str] = None,
) -> int:
    """
    Count sessions that reached the billing queue (Stage 3: BILLING_QUEUE).

    Uses the ``reached_billing`` flag set by the session service on
    BILLING_QUEUE_JOIN.

    Args:
        conn:            Open aiosqlite connection.
        store_id:        Store to query.
        since_timestamp: ISO-8601 lower bound on entry_time (inclusive).
        until_timestamp: ISO-8601 upper bound on entry_time (inclusive, optional).

    Returns:
        Integer count.
    """
    params: list = [store_id, since_timestamp]
    until_clause = ""
    if until_timestamp:
        until_clause = "AND entry_time <= ?"
        params.append(until_timestamp)

    cursor = await conn.execute(
        f"""
        SELECT COUNT(*) FROM visitor_sessions
        WHERE store_id       = ?
          AND is_staff       = 0
          AND is_reentry     = 0
          AND reached_billing = 1
          AND entry_time     >= ?
          {until_clause};
        """,
        params,
    )
    row = await cursor.fetchone()
    return row[0] if row else 0


async def get_funnel_purchase_count(
    conn: aiosqlite.Connection,
    store_id: str,
    since_timestamp: str,
    until_timestamp: Optional[str] = None,
) -> int:
    """
    Count sessions that completed a purchase (Stage 4: PURCHASE).

    Uses the ``converted`` flag set by the POS correlation service.

    Args:
        conn:            Open aiosqlite connection.
        store_id:        Store to query.
        since_timestamp: ISO-8601 lower bound on entry_time (inclusive).
        until_timestamp: ISO-8601 upper bound on entry_time (inclusive, optional).

    Returns:
        Integer count.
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
          AND is_reentry = 0
          AND converted  = 1
          AND entry_time >= ?
          {until_clause};
        """,
        params,
    )
    row = await cursor.fetchone()
    return row[0] if row else 0


async def get_all_funnel_counts(
    conn: aiosqlite.Connection,
    store_id: str,
    since_timestamp: str,
    until_timestamp: Optional[str] = None,
) -> dict[str, int]:
    """
    Return all four funnel stage counts in a single DB round-trip.

    More efficient than calling the four individual functions separately.

    Args:
        conn:            Open aiosqlite connection.
        store_id:        Store to query.
        since_timestamp: ISO-8601 lower bound on entry_time (inclusive).
        until_timestamp: ISO-8601 upper bound on entry_time (inclusive, optional).

    Returns:
        Dict with keys: ``entry``, ``zone_visit``, ``billing``, ``purchase``.
    """
    params: list = [store_id, since_timestamp]
    until_clause = ""
    if until_timestamp:
        until_clause = "AND entry_time <= ?"
        params.append(until_timestamp)

    cursor = await conn.execute(
        f"""
        SELECT
            COUNT(*)                                      AS entry,
            COALESCE(SUM(reached_zone),     0)            AS zone_visit,
            COALESCE(SUM(reached_billing),  0)            AS billing,
            COALESCE(SUM(converted),        0)            AS purchase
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
    if not row:
        return {"entry": 0, "zone_visit": 0, "billing": 0, "purchase": 0}

    return {
        "entry":      row["entry"],
        "zone_visit": row["zone_visit"],
        "billing":    row["billing"],
        "purchase":   row["purchase"],
    }
