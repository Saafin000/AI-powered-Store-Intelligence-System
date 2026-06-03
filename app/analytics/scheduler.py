"""
Analytics scheduler — background task manager for the real-time engine.

Responsibilities
----------------
- Start and stop periodic background tasks using ``asyncio`` tasks.
- Run the queue monitor poll on a configurable interval.
- Run the conversion monitor poll on a configurable interval.
- Run the anomaly detector on a configurable interval.
- Expose start/stop lifecycle functions called from FastAPI's lifespan.
- Provide a status snapshot of all running tasks.

Design principle: the scheduler only calls the three monitor/detector
functions.  No business or detection logic lives here.

Configurable intervals (seconds):
    QUEUE_POLL_INTERVAL      default 15s
    CONVERSION_POLL_INTERVAL default 60s
    ANOMALY_POLL_INTERVAL    default 60s

These can be overridden via environment variables or .env file.

Dependencies
------------
- app.analytics.queue_monitor     (poll_all_stores)
- app.analytics.conversion_monitor (poll_all_stores)
- app.analytics.anomaly_detector  (run_once)
- app.database.connection         (get_db_connection)
- app.dependencies                (get_known_store_ids)
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional

from app.analytics import anomaly_detector
from app.analytics import conversion_monitor
from app.analytics import queue_monitor
from app.database.connection import get_db_connection
from app.dependencies import get_known_store_ids

logger = logging.getLogger(__name__)

# --------------------------------------------------------------------------- #
# Configurable intervals (seconds) — can be set before calling start()
# --------------------------------------------------------------------------- #

QUEUE_POLL_INTERVAL: int = 15      # how often queue depth is sampled
CONVERSION_POLL_INTERVAL: int = 60  # how often conversion rate is sampled
ANOMALY_POLL_INTERVAL: int = 60    # how often all anomaly checks run


# --------------------------------------------------------------------------- #
# Status dataclass
# --------------------------------------------------------------------------- #

@dataclass
class SchedulerStatus:
    """
    Current runtime state of the analytics scheduler.

    Attributes:
        is_running:                True if the scheduler has been started.
        started_at:                ISO-8601 UTC when ``start()`` was called.
        queue_polls:               Total queue poll cycles completed.
        conversion_polls:          Total conversion poll cycles completed.
        anomaly_runs:              Total anomaly detector runs completed.
        last_queue_poll_at:        ISO-8601 UTC of last queue poll.
        last_conversion_poll_at:   ISO-8601 UTC of last conversion poll.
        last_anomaly_run_at:       ISO-8601 UTC of last anomaly run.
        errors:                    Count of poll errors since start.
    """

    is_running: bool = False
    started_at: Optional[str] = None
    queue_polls: int = 0
    conversion_polls: int = 0
    anomaly_runs: int = 0
    last_queue_poll_at: Optional[str] = None
    last_conversion_poll_at: Optional[str] = None
    last_anomaly_run_at: Optional[str] = None
    errors: int = 0


_status = SchedulerStatus()
_tasks: list[asyncio.Task] = []


def get_status() -> SchedulerStatus:
    """
    Return the current scheduler status snapshot.

    Returns:
        ``SchedulerStatus`` dataclass instance.
    """
    return _status


# --------------------------------------------------------------------------- #
# Background loop functions
# --------------------------------------------------------------------------- #

async def _queue_poll_loop() -> None:
    """
    Continuously poll queue depth for all stores every ``QUEUE_POLL_INTERVAL`` seconds.

    Catches all exceptions per iteration so a transient DB error does not
    stop the loop permanently.
    """
    logger.info("Queue poll loop started (interval=%ds).", QUEUE_POLL_INTERVAL)
    while True:
        try:
            conn = get_db_connection()
            store_ids = get_known_store_ids()
            await queue_monitor.poll_all_stores(conn, store_ids)
            _status.queue_polls += 1
            _status.last_queue_poll_at = datetime.now(timezone.utc).isoformat()
        except Exception as exc:  # noqa: BLE001
            _status.errors += 1
            logger.error("Queue poll loop error: %s", exc)
        await asyncio.sleep(QUEUE_POLL_INTERVAL)


async def _conversion_poll_loop() -> None:
    """
    Continuously poll conversion rates for all stores every
    ``CONVERSION_POLL_INTERVAL`` seconds.
    """
    logger.info(
        "Conversion poll loop started (interval=%ds).", CONVERSION_POLL_INTERVAL
    )
    while True:
        try:
            conn = get_db_connection()
            store_ids = get_known_store_ids()
            await conversion_monitor.poll_all_stores(conn, store_ids, window="today")
            _status.conversion_polls += 1
            _status.last_conversion_poll_at = (
                datetime.now(timezone.utc).isoformat()
            )
        except Exception as exc:  # noqa: BLE001
            _status.errors += 1
            logger.error("Conversion poll loop error: %s", exc)
        await asyncio.sleep(CONVERSION_POLL_INTERVAL)


async def _anomaly_run_loop() -> None:
    """
    Continuously run the anomaly detector for all stores every
    ``ANOMALY_POLL_INTERVAL`` seconds.
    """
    logger.info(
        "Anomaly detector loop started (interval=%ds).", ANOMALY_POLL_INTERVAL
    )
    while True:
        try:
            conn = get_db_connection()
            store_ids = get_known_store_ids()
            result = await anomaly_detector.run_once(conn, store_ids)
            summary = anomaly_detector.summarise(result)
            if result.total_active > 0:
                logger.warning("Active anomalies: %s", summary)
            _status.anomaly_runs += 1
            _status.last_anomaly_run_at = datetime.now(timezone.utc).isoformat()
        except Exception as exc:  # noqa: BLE001
            _status.errors += 1
            logger.error("Anomaly run loop error: %s", exc)
        await asyncio.sleep(ANOMALY_POLL_INTERVAL)


# --------------------------------------------------------------------------- #
# Public lifecycle API
# --------------------------------------------------------------------------- #

def start(
    queue_interval: Optional[int] = None,
    conversion_interval: Optional[int] = None,
    anomaly_interval: Optional[int] = None,
) -> None:
    """
    Start all background analytics tasks.

    Must be called from within a running asyncio event loop (i.e. inside
    the FastAPI lifespan handler after the DB connection is open).

    Calling ``start()`` while already running is a no-op (safe).

    Args:
        queue_interval:      Override ``QUEUE_POLL_INTERVAL`` in seconds.
        conversion_interval: Override ``CONVERSION_POLL_INTERVAL`` in seconds.
        anomaly_interval:    Override ``ANOMALY_POLL_INTERVAL`` in seconds.
    """
    global QUEUE_POLL_INTERVAL, CONVERSION_POLL_INTERVAL, ANOMALY_POLL_INTERVAL

    if _status.is_running:
        logger.debug("Scheduler already running — start() is a no-op.")
        return

    if queue_interval is not None:
        QUEUE_POLL_INTERVAL = queue_interval
    if conversion_interval is not None:
        CONVERSION_POLL_INTERVAL = conversion_interval
    if anomaly_interval is not None:
        ANOMALY_POLL_INTERVAL = anomaly_interval

    loop_fns = [_queue_poll_loop, _conversion_poll_loop, _anomaly_run_loop]
    for fn in loop_fns:
        task = asyncio.create_task(fn(), name=fn.__name__)
        _tasks.append(task)

    _status.is_running = True
    _status.started_at = datetime.now(timezone.utc).isoformat()
    logger.info(
        "Analytics scheduler started: queue=%ds conversion=%ds anomaly=%ds",
        QUEUE_POLL_INTERVAL, CONVERSION_POLL_INTERVAL, ANOMALY_POLL_INTERVAL,
    )


async def stop() -> None:
    """
    Cancel all running background analytics tasks gracefully.

    Waits for all tasks to acknowledge cancellation before returning.
    Safe to call if the scheduler was never started.
    """
    if not _status.is_running:
        return

    for task in _tasks:
        task.cancel()

    await asyncio.gather(*_tasks, return_exceptions=True)
    _tasks.clear()

    _status.is_running = False
    logger.info("Analytics scheduler stopped.")


async def run_once_now(conn=None) -> dict:
    """
    Trigger a single synchronous run of all three monitors immediately.

    Useful for testing and for the ``/admin/analytics/run`` debug endpoint.
    Does not affect the periodic schedule.

    Args:
        conn: aiosqlite connection override (uses global if None).

    Returns:
        Summary dict from ``anomaly_detector.summarise``.
    """
    if conn is None:
        conn = get_db_connection()

    store_ids = get_known_store_ids()

    await queue_monitor.poll_all_stores(conn, store_ids)
    await conversion_monitor.poll_all_stores(conn, store_ids)
    result = await anomaly_detector.run_once(conn, store_ids)
    return anomaly_detector.summarise(result)
