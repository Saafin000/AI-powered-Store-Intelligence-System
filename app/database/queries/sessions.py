"""
SQL access layer for the ``visitor_sessions`` table.

Handles session creation (ENTRY / REENTRY), funnel flag updates
(reached_zone, reached_billing), conversion marking, and session closure
(EXIT).  All functions are pure SQL — no business logic.
"""

from __future__ import annotations

from typing import Any, Optional

import aiosqlite


async def insert_session(
    conn: aiosqlite.Connection,
    session: dict[str, Any],
) -> None:
    """
    Insert a new visitor session row.

    Called when an ENTRY or REENTRY event is processed.
    ``exit_time`` and ``duration_seconds`` are NULL at creation.

    Args:
        conn:    Open aiosqlite connection.
        session: Dict with column values matching ``visitor_sessions``.
    """
    await conn.execute(
        """
        INSERT OR IGNORE INTO visitor_sessions (
            session_id, visitor_id, store_id,
            entry_time, exit_time, duration_seconds,
            is_reentry, reentry_count, prior_session_id,
            reached_zone, reached_billing, converted,
            conversion_time, basket_value_inr,
            group_id, group_size, is_staff,
            gender_pred, age_bucket,
            created_at, updated_at
        ) VALUES (
            :session_id, :visitor_id, :store_id,
            :entry_time, NULL, NULL,
            :is_reentry, :reentry_count, :prior_session_id,
            0, 0, 0,
            NULL, NULL,
            :group_id, :group_size, :is_staff,
            :gender_pred, :age_bucket,
            :created_at, :updated_at
        )
        """,
        {
            "session_id":       session["session_id"],
            "visitor_id":       session["visitor_id"],
            "store_id":         session["store_id"],
            "entry_time":       session["entry_time"],
            "is_reentry":       int(session.get("is_reentry", False)),
            "reentry_count":    session.get("reentry_count", 0),
            "prior_session_id": session.get("prior_session_id"),
            "group_id":         session.get("group_id"),
            "group_size":       session.get("group_size"),
            "is_staff":         int(session.get("is_staff", False)),
            "gender_pred":      session.get("gender_pred"),
            "age_bucket":       session.get("age_bucket"),
            "created_at":       session["created_at"],
            "updated_at":       session["updated_at"],
        },
    )


async def close_session(
    conn: aiosqlite.Connection,
    visitor_id: str,
    store_id: str,
    exit_time: str,
    duration_seconds: int,
    updated_at: str,
) -> None:
    """
    Set ``exit_time`` and ``duration_seconds`` on the open session for a visitor.

    Targets the most recent open session (``exit_time IS NULL``) for the
    given visitor in the given store.

    Args:
        conn:             Open aiosqlite connection.
        visitor_id:       Visitor token.
        store_id:         Store scope.
        exit_time:        ISO-8601 UTC exit timestamp.
        duration_seconds: Total visit duration in seconds.
        updated_at:       ISO-8601 UTC server time of this update.
    """
    await conn.execute(
    """
    UPDATE visitor_sessions
    SET exit_time        = ?,
        duration_seconds = ?,
        updated_at       = ?
    WHERE session_id = (
        SELECT session_id
        FROM visitor_sessions
        WHERE visitor_id = ?
          AND store_id   = ?
          AND exit_time IS NULL
        ORDER BY entry_time DESC
        LIMIT 1
    );
    """,
    (
        exit_time,
        duration_seconds,
        updated_at,
        visitor_id,
        store_id,
    ),
)


async def mark_reached_zone(
    conn: aiosqlite.Connection,
    visitor_id: str,
    store_id: str,
    updated_at: str,
) -> None:
    """
    Set ``reached_zone = 1`` on the open session for a visitor.

    Called when a ZONE_ENTER event arrives for a non-billing zone.

    Args:
        conn:       Open aiosqlite connection.
        visitor_id: Visitor token.
        store_id:   Store scope.
        updated_at: ISO-8601 UTC server time.
    """
    await conn.execute(
        """
        UPDATE visitor_sessions
        SET reached_zone = 1,
            updated_at   = ?
        WHERE visitor_id   = ?
          AND store_id     = ?
          AND exit_time IS NULL
          AND reached_zone = 0;
        """,
        (updated_at, visitor_id, store_id),
    )


async def mark_reached_billing(
    conn: aiosqlite.Connection,
    visitor_id: str,
    store_id: str,
    updated_at: str,
) -> None:
    """
    Set ``reached_billing = 1`` on the open session for a visitor.

    Called when a BILLING_QUEUE_JOIN event arrives.

    Args:
        conn:       Open aiosqlite connection.
        visitor_id: Visitor token.
        store_id:   Store scope.
        updated_at: ISO-8601 UTC server time.
    """
    await conn.execute(
        """
        UPDATE visitor_sessions
        SET reached_billing = 1,
            updated_at      = ?
        WHERE visitor_id      = ?
          AND store_id        = ?
          AND exit_time IS NULL
          AND reached_billing = 0;
        """,
        (updated_at, visitor_id, store_id),
    )


async def mark_converted(
    conn: aiosqlite.Connection,
    visitor_id: str,
    store_id: str,
    conversion_time: str,
    basket_value_inr: float,
    updated_at: str,
) -> None:
    """
    Mark the open session as converted with POS transaction details.

    Called by the POS correlation service when a matching transaction
    is found within the 5-minute billing window.

    Args:
        conn:              Open aiosqlite connection.
        visitor_id:        Visitor token.
        store_id:          Store scope.
        conversion_time:   ISO-8601 UTC of the matched POS transaction.
        basket_value_inr:  Total basket value in INR.
        updated_at:        ISO-8601 UTC server time.
    """
    await conn.execute(
        """
        UPDATE visitor_sessions
        SET converted       = 1,
            conversion_time = ?,
            basket_value_inr = ?,
            updated_at      = ?
        WHERE visitor_id  = ?
          AND store_id    = ?
          AND exit_time IS NULL
          AND converted   = 0;
        """,
        (conversion_time, basket_value_inr, updated_at, visitor_id, store_id),
    )


async def increment_reentry_count(
    conn: aiosqlite.Connection,
    prior_session_id: str,
    updated_at: str,
) -> None:
    """
    Increment ``reentry_count`` on the original session when a re-entry occurs.

    Args:
        conn:             Open aiosqlite connection.
        prior_session_id: ``session_id`` of the original visit.
        updated_at:       ISO-8601 UTC server time.
    """
    await conn.execute(
        """
        UPDATE visitor_sessions
        SET reentry_count = reentry_count + 1,
            updated_at    = ?
        WHERE session_id = ?;
        """,
        (updated_at, prior_session_id),
    )


async def get_open_session(
    conn: aiosqlite.Connection,
    visitor_id: str,
    store_id: str,
) -> Optional[aiosqlite.Row]:
    """
    Return the currently open session for a visitor (``exit_time IS NULL``).

    Returns the most recent open session if multiple exist (data anomaly).

    Args:
        conn:       Open aiosqlite connection.
        visitor_id: Visitor token.
        store_id:   Store scope.

    Returns:
        aiosqlite.Row or None if no open session found.
    """
    cursor = await conn.execute(
        """
        SELECT * FROM visitor_sessions
        WHERE visitor_id = ?
          AND store_id   = ?
          AND exit_time IS NULL
        ORDER BY entry_time DESC
        LIMIT 1;
        """,
        (visitor_id, store_id),
    )
    return await cursor.fetchone()


async def get_latest_closed_session(
    conn: aiosqlite.Connection,
    visitor_id: str,
    store_id: str,
) -> Optional[aiosqlite.Row]:
    """
    Return the most recently closed session for a visitor.

    Used by the Re-ID service to look up ``prior_session_id`` when a
    REENTRY event is being processed.

    Args:
        conn:       Open aiosqlite connection.
        visitor_id: Visitor token.
        store_id:   Store scope.

    Returns:
        aiosqlite.Row or None if no closed session found.
    """
    cursor = await conn.execute(
        """
        SELECT * FROM visitor_sessions
        WHERE visitor_id    = ?
          AND store_id      = ?
          AND exit_time IS NOT NULL
        ORDER BY exit_time DESC
        LIMIT 1;
        """,
        (visitor_id, store_id),
    )
    return await cursor.fetchone()


async def get_active_visitor_count(
    conn: aiosqlite.Connection,
    store_id: str,
) -> int:
    """
    Count sessions currently inside the store (``exit_time IS NULL``).

    Staff sessions are excluded.

    Args:
        conn:     Open aiosqlite connection.
        store_id: Store to count.

    Returns:
        Integer count.
    """
    cursor = await conn.execute(
        """
        SELECT COUNT(*) FROM visitor_sessions
        WHERE store_id   = ?
          AND is_staff   = 0
          AND exit_time IS NULL;
        """,
        (store_id,),
    )
    row = await cursor.fetchone()
    return row[0] if row else 0
