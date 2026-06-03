"""
Session service — visitor session lifecycle management.

Responsibilities
----------------
- Open a new session row when an ENTRY or REENTRY event arrives.
- Close the session row when an EXIT event arrives.
- Set funnel flags (reached_zone, reached_billing) as zone events arrive.
- Mark sessions as converted when the POS correlation window matches.
- Increment reentry_count on the original session for REENTRY events.

No SQL is written here.  All DB mutations go through
``app.database.queries.sessions``.

Dependencies
------------
- app.database.queries.sessions  (all session mutations)
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone
from typing import Any, Optional

import aiosqlite

from app.database.queries import sessions as sessions_q

logger = logging.getLogger(__name__)


def _utc_now() -> str:
    """Return the current UTC time as an ISO-8601 string."""
    return datetime.now(timezone.utc).isoformat()


def _duration_seconds(entry_time: str, exit_time: str) -> int:
    """
    Compute integer seconds between two ISO-8601 UTC timestamps.

    Returns 0 if parsing fails (defensive — should not happen in normal flow).

    Args:
        entry_time: ISO-8601 UTC string of session start.
        exit_time:  ISO-8601 UTC string of session end.

    Returns:
        Non-negative integer seconds.
    """
    try:
        t_entry = datetime.fromisoformat(entry_time.replace("Z", "+00:00"))
        t_exit = datetime.fromisoformat(exit_time.replace("Z", "+00:00"))
        delta = int((t_exit - t_entry).total_seconds())
        return max(0, delta)
    except Exception:  # noqa: BLE001
        logger.warning(
            "Could not compute duration between %s and %s", entry_time, exit_time
        )
        return 0


async def open_session(
    conn: aiosqlite.Connection,
    event: dict[str, Any],
) -> str:
    """
    Create a new visitor session row from an ENTRY event.

    Generates a new ``session_id`` (UUID v4) and inserts the row.
    The session is open (``exit_time=NULL``) until ``close_session`` is called.

    Args:
        conn:  Open aiosqlite connection.
        event: Validated ENTRY event dict (from the ingest pipeline).

    Returns:
        The new ``session_id`` string.
    """
    session_id = str(uuid.uuid4())
    now = _utc_now()

    session: dict[str, Any] = {
        "session_id":       session_id,
        "visitor_id":       event["visitor_id"],
        "store_id":         event["store_id"],
        "entry_time":       event["timestamp"],
        "is_reentry":       False,
        "reentry_count":    0,
        "prior_session_id": None,
        "group_id":         event.get("group_id"),
        "group_size":       event.get("group_size"),
        "is_staff":         event.get("is_staff", False),
        "gender_pred":      event.get("gender_pred"),
        "age_bucket":       event.get("age_bucket"),
        "created_at":       now,
        "updated_at":       now,
    }

    await sessions_q.insert_session(conn, session)
    logger.debug(
        "Opened session %s for visitor %s in store %s",
        session_id, event["visitor_id"], event["store_id"],
    )
    return session_id


async def open_reentry_session(
    conn: aiosqlite.Connection,
    event: dict[str, Any],
    prior_session_id: str,
) -> str:
    """
    Create a new visitor session row from a REENTRY event.

    Inserts with ``is_reentry=1`` and links ``prior_session_id``.
    Also increments ``reentry_count`` on the original session.

    Args:
        conn:             Open aiosqlite connection.
        event:            Validated REENTRY event dict.
        prior_session_id: ``session_id`` of the original visit to link.

    Returns:
        The new ``session_id`` string.
    """
    session_id = str(uuid.uuid4())
    now = _utc_now()

    session: dict[str, Any] = {
        "session_id":       session_id,
        "visitor_id":       event["visitor_id"],
        "store_id":         event["store_id"],
        "entry_time":       event["timestamp"],
        "is_reentry":       True,
        "reentry_count":    0,
        "prior_session_id": prior_session_id,
        "group_id":         event.get("group_id"),
        "group_size":       event.get("group_size"),
        "is_staff":         event.get("is_staff", False),
        "gender_pred":      event.get("gender_pred"),
        "age_bucket":       event.get("age_bucket"),
        "created_at":       now,
        "updated_at":       now,
    }

    await sessions_q.insert_session(conn, session)
    await sessions_q.increment_reentry_count(conn, prior_session_id, now)

    logger.debug(
        "Opened re-entry session %s for visitor %s (prior=%s)",
        session_id, event["visitor_id"], prior_session_id,
    )
    return session_id


async def close_session(
    conn: aiosqlite.Connection,
    event: dict[str, Any],
) -> None:
    """
    Close the open session for a visitor on EXIT.

    Computes ``duration_seconds`` from entry_time (fetched from the open
    session row) and the EXIT event timestamp.

    Args:
        conn:  Open aiosqlite connection.
        event: Validated EXIT event dict.
    """
    now = _utc_now()
    visitor_id = event["visitor_id"]
    store_id = event["store_id"]
    exit_time = event["timestamp"]

    # Fetch open session to compute duration
    open_sess = await sessions_q.get_open_session(conn, visitor_id, store_id)
    if open_sess is None:
        logger.warning(
            "EXIT for visitor %s in store %s but no open session found — skipping close.",
            visitor_id, store_id,
        )
        return

    duration = _duration_seconds(open_sess["entry_time"], exit_time)
    await sessions_q.close_session(
        conn, visitor_id, store_id, exit_time, duration, now
    )
    logger.debug(
        "Closed session for visitor %s in store %s (duration=%ds)",
        visitor_id, store_id, duration,
    )


async def handle_zone_enter(
    conn: aiosqlite.Connection,
    event: dict[str, Any],
) -> None:
    """
    Process a ZONE_ENTER event and update session funnel flags.

    Sets ``reached_zone=1`` for non-billing zones.
    Sets ``reached_billing=1`` for BILLING zone entries.
    Staff events are ignored (funnel tracks customers only).

    Args:
        conn:  Open aiosqlite connection.
        event: Validated ZONE_ENTER event dict.
    """
    if event.get("is_staff"):
        return

    now = _utc_now()
    visitor_id = event["visitor_id"]
    store_id = event["store_id"]
    zone_type = event.get("zone_type", "")

    if zone_type == "BILLING":
        await sessions_q.mark_reached_billing(conn, visitor_id, store_id, now)
        logger.debug("Visitor %s reached billing in store %s", visitor_id, store_id)
    else:
        await sessions_q.mark_reached_zone(conn, visitor_id, store_id, now)
        logger.debug("Visitor %s reached floor zone in store %s", visitor_id, store_id)


async def handle_billing_queue_join(
    conn: aiosqlite.Connection,
    event: dict[str, Any],
) -> None:
    """
    Process a BILLING_QUEUE_JOIN event.

    Ensures ``reached_billing=1`` is set on the session (in case the
    ZONE_ENTER for billing was missed due to camera overlap dedup).

    Args:
        conn:  Open aiosqlite connection.
        event: Validated BILLING_QUEUE_JOIN event dict.
    """
    if event.get("is_staff"):
        return

    now = _utc_now()
    await sessions_q.mark_reached_billing(
        conn, event["visitor_id"], event["store_id"], now
    )


async def mark_session_converted(
    conn: aiosqlite.Connection,
    visitor_id: str,
    store_id: str,
    conversion_time: str,
    basket_value_inr: float,
) -> None:
    """
    Mark the open session as converted after a POS transaction match.

    Called by the POS correlation logic in ``event_ingestion_service``
    when a billing queue visitor is matched to a POS transaction.

    Args:
        conn:              Open aiosqlite connection.
        visitor_id:        Visitor token.
        store_id:          Store scope.
        conversion_time:   ISO-8601 UTC timestamp of matched transaction.
        basket_value_inr:  Total basket value in INR.
    """
    now = _utc_now()
    await sessions_q.mark_converted(
        conn, visitor_id, store_id, conversion_time, basket_value_inr, now
    )
    logger.debug(
        "Marked visitor %s as converted in store %s (basket=%.2f INR)",
        visitor_id, store_id, basket_value_inr,
    )


async def get_open_session(
    conn: aiosqlite.Connection,
    visitor_id: str,
    store_id: str,
) -> Optional[Any]:
    """
    Return the open session row for a visitor, or None.

    Thin pass-through to the query layer.  Used by the ingest service
    to check session state before processing events.

    Args:
        conn:       Open aiosqlite connection.
        visitor_id: Visitor token.
        store_id:   Store scope.

    Returns:
        aiosqlite.Row or None.
    """
    return await sessions_q.get_open_session(conn, visitor_id, store_id)


async def get_latest_closed_session(
    conn: aiosqlite.Connection,
    visitor_id: str,
    store_id: str,
) -> Optional[Any]:
    """
    Return the most recently closed session for a visitor.

    Used to resolve ``prior_session_id`` when a REENTRY event arrives.

    Args:
        conn:       Open aiosqlite connection.
        visitor_id: Visitor token.
        store_id:   Store scope.

    Returns:
        aiosqlite.Row or None.
    """
    return await sessions_q.get_latest_closed_session(conn, visitor_id, store_id)
