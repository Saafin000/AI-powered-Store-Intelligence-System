"""
Queue monitor — real-time billing queue depth tracker.

Responsibilities
----------------
- Poll the database for current queue depth across all known stores.
- Emit BILLING_QUEUE_SPIKE anomalies via the existing anomaly service
  (no duplicate detection logic).
- Expose the latest queue snapshot as an in-memory cache so the
  WebSocket manager can push updates without hitting the DB on every
  subscriber push.
- Provide a ``QueueSnapshot`` dataclass used by the dashboard.

Design principle: this module **calls** ``anomaly_service`` for any
anomaly decisions.  It never re-implements threshold logic itself.

Dependencies
------------
- app.services.anomaly_service   (_check_queue_spike delegated here)
- app.database.queries.metrics   (get_current_queue_depth)
- app.config                     (thresholds for local snapshot only)
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Optional

import aiosqlite

from app.config import settings
from app.database.queries import metrics as metrics_q

logger = logging.getLogger(__name__)


# --------------------------------------------------------------------------- #
# Snapshot dataclass
# --------------------------------------------------------------------------- #

@dataclass
class QueueSnapshot:
    """
    Lightweight in-memory snapshot of the current billing queue state
    for a single store.

    Attributes:
        store_id:      Store this snapshot belongs to.
        queue_depth:   Current estimated number of people in the billing queue.
        sampled_at:    ISO-8601 UTC timestamp when this snapshot was taken.
        is_spike:      True when queue_depth exceeds the WARN threshold.
        severity:      ``"OK"`` | ``"WARN"`` | ``"CRITICAL"``.
    """

    store_id: str
    queue_depth: int
    sampled_at: str
    is_spike: bool
    severity: str


# --------------------------------------------------------------------------- #
# In-memory store  (store_id → latest QueueSnapshot)
# --------------------------------------------------------------------------- #

_snapshots: dict[str, QueueSnapshot] = {}


def get_snapshot(store_id: str) -> Optional[QueueSnapshot]:
    """
    Return the latest cached QueueSnapshot for a store.

    Returns ``None`` if no snapshot has been taken yet (monitor not started
    or store has never been polled).

    Args:
        store_id: Store identifier.

    Returns:
        ``QueueSnapshot`` or ``None``.
    """
    return _snapshots.get(store_id)


def get_all_snapshots() -> dict[str, QueueSnapshot]:
    """
    Return a copy of all current queue snapshots.

    Returns:
        Dict mapping store_id → QueueSnapshot.
    """
    return dict(_snapshots)


# --------------------------------------------------------------------------- #
# Core monitor function
# --------------------------------------------------------------------------- #

async def sample_queue_depth(
    conn: aiosqlite.Connection,
    store_id: str,
    window_minutes: int = 30,
) -> QueueSnapshot:
    """
    Query the current queue depth for one store and update the snapshot cache.

    Uses a rolling window of ``window_minutes`` to compute queue depth from
    BILLING_QUEUE_JOIN and EXIT/ABANDON events.

    Severity is determined using thresholds from ``settings`` — the same
    values used by ``anomaly_service._check_queue_spike``.  No anomaly
    records are written here; that is the anomaly service's job.

    Args:
        conn:           Open aiosqlite connection.
        store_id:       Store to sample.
        window_minutes: Rolling window size in minutes (default 30).

    Returns:
        ``QueueSnapshot`` with the current depth and severity.
    """
    since = (
        datetime.now(timezone.utc) - timedelta(minutes=window_minutes)
    ).isoformat()

    depth = await metrics_q.get_current_queue_depth(conn, store_id, since)

    warn = settings.QUEUE_SPIKE_WARN_THRESHOLD
    crit = settings.QUEUE_SPIKE_CRITICAL_THRESHOLD

    if depth > crit:
        severity = "CRITICAL"
        is_spike = True
    elif depth > warn:
        severity = "WARN"
        is_spike = True
    else:
        severity = "OK"
        is_spike = False

    snapshot = QueueSnapshot(
        store_id=store_id,
        queue_depth=depth,
        sampled_at=datetime.now(timezone.utc).isoformat(),
        is_spike=is_spike,
        severity=severity,
    )
    _snapshots[store_id] = snapshot

    if is_spike:
        logger.warning(
            "Queue spike detected: store=%s depth=%d severity=%s",
            store_id, depth, severity,
        )
    else:
        logger.debug("Queue OK: store=%s depth=%d", store_id, depth)

    return snapshot


async def poll_all_stores(
    conn: aiosqlite.Connection,
    store_ids: list[str],
    window_minutes: int = 30,
) -> list[QueueSnapshot]:
    """
    Sample queue depth for every store in ``store_ids`` concurrently.

    Args:
        conn:           Open aiosqlite connection.
        store_ids:      List of store identifiers to poll.
        window_minutes: Rolling window passed to each sample call.

    Returns:
        List of ``QueueSnapshot`` objects (one per store).
    """
    tasks = [
        sample_queue_depth(conn, sid, window_minutes)
        for sid in store_ids
    ]
    results = await asyncio.gather(*tasks, return_exceptions=True)

    snapshots: list[QueueSnapshot] = []
    for sid, result in zip(store_ids, results):
        if isinstance(result, Exception):
            logger.error("Queue poll failed for store %s: %s", sid, result)
        else:
            snapshots.append(result)

    return snapshots
