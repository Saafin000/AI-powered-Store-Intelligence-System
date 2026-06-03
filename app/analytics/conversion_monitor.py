"""
Conversion monitor — real-time conversion rate tracker.

Responsibilities
----------------
- Compute the current-window conversion rate for each known store.
- Track a rolling in-memory history of recent conversion snapshots so
  the dashboard can show a sparkline trend without hitting the DB each
  time.
- Expose ``ConversionSnapshot`` for use by the WebSocket manager and
  dashboard.
- Detect whether today's rate has dropped below the rolling average —
  but delegate the actual anomaly record to ``anomaly_service``.

Design principle: no anomaly insertion here.  This monitor provides
the data; ``anomaly_service._check_conversion_drop`` decides whether
to write an anomaly row.

Dependencies
------------
- app.database.queries.metrics   (get_conversion_stats, get_session_count_for_window)
- app.config                     (CONVERSION_DROP_PCT for local severity label)
"""

from __future__ import annotations

import logging
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Optional

import aiosqlite

from app.config import settings
from app.database.queries import metrics as metrics_q

logger = logging.getLogger(__name__)

# How many historical snapshots to keep per store (for sparkline)
_HISTORY_SIZE = 60


# --------------------------------------------------------------------------- #
# Snapshot dataclass
# --------------------------------------------------------------------------- #

@dataclass
class ConversionSnapshot:
    """
    In-memory snapshot of the current conversion rate for a single store.

    Attributes:
        store_id:         Store this snapshot belongs to.
        conversion_rate:  Current window conversion rate (0.0–100.0).
        converted_count:  Number of converted sessions in the window.
        total_sessions:   Total unique sessions in the window.
        sampled_at:       ISO-8601 UTC when this snapshot was taken.
        window:           Window mode used (``"today"`` | ``"last_hour"``).
        data_confidence:  ``"HIGH"`` or ``"LOW"`` (< 20 sessions = LOW).
    """

    store_id: str
    conversion_rate: float
    converted_count: int
    total_sessions: int
    sampled_at: str
    window: str
    data_confidence: str


# --------------------------------------------------------------------------- #
# In-memory stores
# --------------------------------------------------------------------------- #

# Latest snapshot per store
_snapshots: dict[str, ConversionSnapshot] = {}

# Rolling history per store — deque of (sampled_at, conversion_rate)
_history: dict[str, deque] = {}


def get_snapshot(store_id: str) -> Optional[ConversionSnapshot]:
    """
    Return the latest cached ConversionSnapshot for a store.

    Args:
        store_id: Store identifier.

    Returns:
        ``ConversionSnapshot`` or ``None`` if not yet sampled.
    """
    return _snapshots.get(store_id)


def get_history(store_id: str) -> list[tuple[str, float]]:
    """
    Return the rolling history of (sampled_at, conversion_rate) tuples.

    Up to ``_HISTORY_SIZE`` most recent entries per store.

    Args:
        store_id: Store identifier.

    Returns:
        List of (ISO-8601 timestamp, rate) tuples, oldest first.
    """
    return list(_history.get(store_id, deque()))


# --------------------------------------------------------------------------- #
# Core monitor function
# --------------------------------------------------------------------------- #

async def sample_conversion_rate(
    conn: aiosqlite.Connection,
    store_id: str,
    window: str = "today",
) -> ConversionSnapshot:
    """
    Query the conversion rate for one store and update the snapshot cache.

    Args:
        conn:     Open aiosqlite connection.
        store_id: Store to sample.
        window:   ``"today"`` (midnight–now) or ``"last_hour"``.

    Returns:
        ``ConversionSnapshot`` with the current rate and session counts.
    """
    now = datetime.now(timezone.utc)

    if window == "last_hour":
        since = (now - timedelta(hours=1)).isoformat()
        until = None
    else:
        since = now.replace(hour=0, minute=0, second=0, microsecond=0).isoformat()
        until = None

    stats = await metrics_q.get_conversion_stats(conn, store_id, since, until)
    session_count = await metrics_q.get_session_count_for_window(
        conn, store_id, since, until
    )

    confidence = (
        "HIGH"
        if session_count >= settings.DASHBOARD_LOW_CONFIDENCE_SESSION_THRESHOLD
        else "LOW"
    )
    sampled_at = now.isoformat()

    snapshot = ConversionSnapshot(
        store_id=store_id,
        conversion_rate=stats["conversion_rate"],
        converted_count=stats["converted_count"],
        total_sessions=stats["total_sessions"],
        sampled_at=sampled_at,
        window=window,
        data_confidence=confidence,
    )

    # Update latest snapshot
    _snapshots[store_id] = snapshot

    # Update rolling history
    if store_id not in _history:
        _history[store_id] = deque(maxlen=_HISTORY_SIZE)
    _history[store_id].append((sampled_at, stats["conversion_rate"]))

    logger.debug(
        "Conversion sampled: store=%s rate=%.2f%% sessions=%d confidence=%s",
        store_id, stats["conversion_rate"], stats["total_sessions"], confidence,
    )

    return snapshot


async def poll_all_stores(
    conn: aiosqlite.Connection,
    store_ids: list[str],
    window: str = "today",
) -> list[ConversionSnapshot]:
    """
    Sample conversion rate for every store sequentially.

    Sequential (not concurrent) to avoid SQLite WAL contention on write-heavy
    ingest periods.

    Args:
        conn:      Open aiosqlite connection.
        store_ids: List of store identifiers to poll.
        window:    Window mode passed to each sample call.

    Returns:
        List of ``ConversionSnapshot`` objects (one per store).
    """
    snapshots: list[ConversionSnapshot] = []
    for sid in store_ids:
        try:
            snap = await sample_conversion_rate(conn, sid, window)
            snapshots.append(snap)
        except Exception as exc:  # noqa: BLE001
            logger.error("Conversion poll failed for store %s: %s", sid, exc)
    return snapshots


def get_trend(store_id: str, n: int = 5) -> str:
    """
    Return a simple trend indicator for the last ``n`` conversion snapshots.

    Args:
        store_id: Store identifier.
        n:        Number of recent samples to evaluate.

    Returns:
        ``"UP"`` if the last sample is higher than the n-period mean,
        ``"DOWN"`` if lower,
        ``"FLAT"`` if within ±1% or insufficient data.
    """
    hist = list(_history.get(store_id, []))
    if len(hist) < 2:
        return "FLAT"

    recent = hist[-n:]
    rates = [r for _, r in recent]
    if len(rates) < 2:
        return "FLAT"

    mean = sum(rates[:-1]) / len(rates[:-1])
    last = rates[-1]

    if last > mean + 1.0:
        return "UP"
    if last < mean - 1.0:
        return "DOWN"
    return "FLAT"
