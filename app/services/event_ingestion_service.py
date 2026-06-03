"""
Event ingestion service — core pipeline for POST /events/ingest.

Responsibilities
----------------
1. Receive a validated ``IngestBatch`` from the route handler.
2. Separate new events from duplicates using existing event_id lookup.
3. Validate each new event independently (partial-success semantics).
4. Persist new events via the events query layer.
5. Drive session lifecycle via ``session_service``.
6. Attempt POS correlation for every BILLING_QUEUE_JOIN event.
7. Return a structured result (accepted / rejected / duplicates / errors).

No SQL is written here.  All DB access goes through:
- app.database.queries.events
- app.services.session_service (which calls app.database.queries.sessions)

Dependencies
------------
- app.database.queries.events
- app.services.session_service
- app.config  (POS correlation window, late-arrival tolerance)
"""

from __future__ import annotations

import csv
import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

import aiosqlite

from app.config import settings
from app.database.connection import transaction
from app.database.queries import events as events_q
from app.services import session_service

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------#
# POS data — loaded once at startup into memory for fast correlation
# ---------------------------------------------------------------------------#

# List of dicts: {store_id, transaction_ts (ISO-8601), basket_value_inr}
# Grouped as a lookup: store_id → sorted list of (transaction_ts, basket_value)
_pos_index: dict[str, list[tuple[str, float]]] = {}


def load_pos_data(csv_path: Optional[Path] = None) -> int:
    """
    Load pos_transactions.csv into an in-memory index for POS correlation.

    Groups line items by ``(store_id, order_date, order_time)`` basket and
    sums ``total_amount`` per basket.  The index maps each store_id to a
    sorted list of ``(transaction_ts_iso, basket_value_inr)`` tuples.

    Called once during application startup (FastAPI lifespan).

    Args:
        csv_path: Path to pos_transactions.csv.
                  Defaults to ``settings.POS_DATA_PATH``.

    Returns:
        Number of unique baskets loaded.
    """
    global _pos_index
    _pos_index = {}

    path = csv_path or settings.POS_DATA_PATH
    if not path.exists():
        logger.warning("POS data file not found at %s — correlation disabled.", path)
        return 0

    # basket_key → (store_id, transaction_ts, basket_value accumulator)
    baskets: dict[str, dict[str, Any]] = {}

    with open(path, newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        for row in reader:
            store_id = row.get("store_id", "").strip()
            order_date = row.get("order_date", "").strip()   # "DD-MM-YYYY"
            order_time = row.get("order_time", "").strip()   # "HH:MM:SS"
            amount_str = row.get("total_amount", "0").strip()

            if not (store_id and order_date and order_time):
                continue

            try:
                amount = float(amount_str)
            except ValueError:
                amount = 0.0

            # Build ISO-8601 timestamp from DD-MM-YYYY + HH:MM:SS
            try:
                dt = datetime.strptime(
                    f"{order_date} {order_time}", "%d-%m-%Y %H:%M:%S"
                ).replace(tzinfo=timezone.utc)
                ts_iso = dt.isoformat()
            except ValueError:
                continue

            basket_key = f"{store_id}|{order_date}|{order_time}"
            if basket_key not in baskets:
                baskets[basket_key] = {
                    "store_id": store_id,
                    "ts_iso": ts_iso,
                    "basket_value": 0.0,
                }
            baskets[basket_key]["basket_value"] += amount

    # Build the lookup index
    for bk, bdata in baskets.items():
        sid = bdata["store_id"]
        if sid not in _pos_index:
            _pos_index[sid] = []
        _pos_index[sid].append((bdata["ts_iso"], round(bdata["basket_value"], 2)))

    # Sort each store's list by timestamp for binary-search efficiency
    for sid in _pos_index:
        _pos_index[sid].sort(key=lambda x: x[0])

    total = sum(len(v) for v in _pos_index.values())
    logger.info("POS data loaded: %d baskets across %d stores.", total, len(_pos_index))
    return total


def _find_pos_match(
    store_id: str,
    billing_join_ts: str,
) -> Optional[tuple[str, float]]:
    """
    Find a POS transaction within the correlation window after billing join.

    Searches the in-memory POS index for a basket whose timestamp falls in
    ``[billing_join_ts, billing_join_ts + POS_CORRELATION_WINDOW_MINUTES]``.

    Args:
        store_id:        Store to scope the search.
        billing_join_ts: ISO-8601 UTC when the visitor joined the billing queue.

    Returns:
        ``(transaction_ts_iso, basket_value_inr)`` if a match is found,
        ``None`` otherwise.
    """
    baskets = _pos_index.get(store_id, [])
    if not baskets:
        return None

    try:
        join_dt = datetime.fromisoformat(billing_join_ts.replace("Z", "+00:00"))
    except ValueError:
        return None

    window_end = join_dt + timedelta(minutes=settings.POS_CORRELATION_WINDOW_MINUTES)

    for ts_iso, basket_value in baskets:
        try:
            txn_dt = datetime.fromisoformat(ts_iso.replace("Z", "+00:00"))
        except ValueError:
            continue
        if join_dt <= txn_dt <= window_end:
            return ts_iso, basket_value

    return None


# ---------------------------------------------------------------------------#
# Result dataclass
# ---------------------------------------------------------------------------#

@dataclass
class IngestResult:
    """
    Structured result returned by ``ingest_events``.

    Consumed by the route handler to build the HTTP response.

    Attributes:
        accepted:   Number of events successfully stored.
        rejected:   Number of events that failed validation or processing.
        duplicates: Number of events already in the DB (not an error).
        errors:     Per-event error details for rejected events.
    """

    accepted: int = 0
    rejected: int = 0
    duplicates: int = 0
    errors: list[dict[str, Any]] = field(default_factory=list)


# ---------------------------------------------------------------------------#
# Main ingest function
# ---------------------------------------------------------------------------#

async def ingest_events(
    conn: aiosqlite.Connection,
    events: list[dict[str, Any]],
) -> IngestResult:
    """
    Persist a batch of validated events and drive session/POS side effects.

    Processing steps per event:
    1. Skip duplicates (event_id already in DB).
    2. Check late-arrival tolerance (flag but still accept).
    3. Persist via ``events_q.insert_event``.
    4. Drive session lifecycle via ``session_service``.
    5. Attempt POS correlation for BILLING_QUEUE_JOIN events.

    All events in the batch share a single transaction — if the DB write
    fails for one event it is recorded as an error and the loop continues
    (partial-success semantics).

    Args:
        conn:   Open aiosqlite connection.
        events: List of event dicts (already Pydantic-validated and
                serialised to dict by the route handler).

    Returns:
        ``IngestResult`` with counts and per-event error details.
    """
    result = IngestResult()
    now_iso = datetime.now(timezone.utc).isoformat()

    # --- Step 1: bulk dedup check ---
    all_ids = [e["event_id"] for e in events]
    existing_ids = await events_q.get_existing_event_ids(conn, all_ids)

    for event in events:
        eid = event["event_id"]

        if eid in existing_ids:
            result.duplicates += 1
            continue

        # --- Step 2: late-arrival flag ---
        event["ingested_at"] = now_iso
        event["is_late_arrival"] = _is_late_arrival(event.get("timestamp", ""), now_iso)

        # --- Step 3: persist ---
        try:
            async with transaction(conn):
                await events_q.insert_event(conn, event)
                await _drive_session(conn, event)
        except Exception as exc:  # noqa: BLE001
            logger.error("Failed to persist event %s: %s", eid, exc)
            result.rejected += 1
            result.errors.append({
                "event_id": eid,
                "reason":   str(exc),
                "field":    None,
            })
            continue

        result.accepted += 1

    return result


def _is_late_arrival(event_ts: str, ingested_at: str) -> bool:
    """
    Return True if the event timestamp is older than the late-arrival tolerance.

    An event is considered late if it was generated more than
    ``INGEST_LATE_ARRIVAL_TOLERANCE_SECONDS`` before it was ingested.
    This can happen when the pipeline batches events for several seconds.

    Args:
        event_ts:    ISO-8601 UTC clip timestamp from the event.
        ingested_at: ISO-8601 UTC server receipt time.

    Returns:
        True if the gap exceeds tolerance, False otherwise (including on
        parse errors).
    """
    try:
        t_event = datetime.fromisoformat(event_ts.replace("Z", "+00:00"))
        t_ingest = datetime.fromisoformat(ingested_at.replace("Z", "+00:00"))
        gap = (t_ingest - t_event).total_seconds()
        return gap > settings.INGEST_LATE_ARRIVAL_TOLERANCE_SECONDS
    except Exception:  # noqa: BLE001
        return False


async def _drive_session(
    conn: aiosqlite.Connection,
    event: dict[str, Any],
) -> None:
    """
    Route a single event to the appropriate session lifecycle handler.

    Called inside a transaction after the event is persisted.  Failures
    here propagate up to the caller which records them as errors.

    Args:
        conn:  Open aiosqlite connection (inside active transaction).
        event: Event dict with ``event_type`` discriminating the handler.
    """
    etype = event.get("event_type")

    if etype == "ENTRY":
        await session_service.open_session(conn, event)

    elif etype == "REENTRY":
        # Resolve prior_session_id from event field or DB lookup
        prior_id = event.get("prior_session_id")
        if not prior_id:
            closed = await session_service.get_latest_closed_session(
                conn, event["visitor_id"], event["store_id"]
            )
            prior_id = closed["session_id"] if closed else None

        if prior_id:
            await session_service.open_reentry_session(conn, event, prior_id)
        else:
            # No prior session found — treat as a new ENTRY
            logger.warning(
                "REENTRY for visitor %s has no prior session — opening as ENTRY.",
                event["visitor_id"],
            )
            await session_service.open_session(conn, event)

    elif etype == "EXIT":
        await session_service.close_session(conn, event)

    elif etype == "ZONE_ENTER":
        await session_service.handle_zone_enter(conn, event)

    elif etype == "BILLING_QUEUE_JOIN":
        await session_service.handle_billing_queue_join(conn, event)
        await _attempt_pos_correlation(conn, event)

    # ZONE_EXIT, ZONE_DWELL, BILLING_QUEUE_ABANDON:
    # No session flag changes needed — stored for metric queries only.


async def _attempt_pos_correlation(
    conn: aiosqlite.Connection,
    event: dict[str, Any],
) -> None:
    """
    Attempt to match a BILLING_QUEUE_JOIN event to a POS transaction.

    Uses the in-memory POS index to find a basket within the configured
    time window.  If a match is found, marks the visitor's session as
    converted via ``session_service.mark_session_converted``.

    Args:
        conn:  Open aiosqlite connection.
        event: BILLING_QUEUE_JOIN event dict.
    """
    store_id = event["store_id"]
    visitor_id = event["visitor_id"]
    billing_ts = event.get("timestamp", "")

    match = _find_pos_match(store_id, billing_ts)
    if match:
        conversion_time, basket_value = match
        await session_service.mark_session_converted(
            conn, visitor_id, store_id, conversion_time, basket_value
        )
        logger.debug(
            "POS match for visitor %s in store %s at %s (%.2f INR)",
            visitor_id, store_id, conversion_time, basket_value,
        )
    else:
        logger.debug(
            "No POS match for visitor %s in store %s within %d-min window.",
            visitor_id, store_id, settings.POS_CORRELATION_WINDOW_MINUTES,
        )
