"""
Anomaly detector — background wrapper around the anomaly service.

Responsibilities
----------------
- Run all four anomaly checks for every known store on a configurable
  interval (driven by the scheduler).
- Collect the list of newly detected or newly resolved anomalies after
  each run and expose them via ``get_latest_run_results``.
- Notify registered callbacks (e.g. WebSocket manager) when anomaly
  state changes for a store.

Design principle: ALL detection logic lives in ``app.services.anomaly_service``.
This module only calls ``anomaly_service.get_anomalies`` and manages the
background scheduling concern.  No threshold values are defined here.

Dependencies
------------
- app.services.anomaly_service  (get_anomalies — the single source of truth)
- app.dependencies              (get_zone_ids_for_store, get_known_store_ids)
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Callable, Coroutine, Optional

import aiosqlite

from app.dependencies import get_known_store_ids, get_zone_ids_for_store
from app.models.anomalies import AnomalyItem, AnomalyResponse
from app.services import anomaly_service as ans

logger = logging.getLogger(__name__)

# Callback type: async function(store_id, anomaly_response) → None
AnomalyCallback = Callable[[str, AnomalyResponse], Coroutine]


# --------------------------------------------------------------------------- #
# Run result dataclass
# --------------------------------------------------------------------------- #

@dataclass
class DetectorRunResult:
    """
    Result of a single anomaly detector run across all stores.

    Attributes:
        ran_at:          ISO-8601 UTC timestamp of the run.
        stores_checked:  Number of stores evaluated.
        total_active:    Total active anomalies across all stores.
        by_store:        Dict mapping store_id → AnomalyResponse.
        errors:          Dict mapping store_id → error message for failed checks.
    """

    ran_at: str
    stores_checked: int
    total_active: int
    by_store: dict[str, AnomalyResponse] = field(default_factory=dict)
    errors: dict[str, str] = field(default_factory=dict)


# --------------------------------------------------------------------------- #
# Module state
# --------------------------------------------------------------------------- #

_latest_result: Optional[DetectorRunResult] = None
_callbacks: list[AnomalyCallback] = []


def get_latest_run_result() -> Optional[DetectorRunResult]:
    """
    Return the result of the most recent anomaly detector run.

    Returns:
        ``DetectorRunResult`` or ``None`` if no run has completed yet.
    """
    return _latest_result


def register_callback(callback: AnomalyCallback) -> None:
    """
    Register an async callback to be called after each detector run.

    The callback receives ``(store_id, AnomalyResponse)`` and is called
    once per store that has active anomalies.  Used by the WebSocket
    manager to push anomaly updates to subscribers.

    Args:
        callback: Async callable accepting (store_id, AnomalyResponse).
    """
    _callbacks.append(callback)
    logger.debug("Anomaly detector callback registered: %s", callback)


def clear_callbacks() -> None:
    """Remove all registered callbacks. Used in tests."""
    _callbacks.clear()


# --------------------------------------------------------------------------- #
# Core run function
# --------------------------------------------------------------------------- #

async def run_once(
    conn: aiosqlite.Connection,
    store_ids: Optional[list[str]] = None,
) -> DetectorRunResult:
    """
    Run all anomaly checks for every store and return a summary result.

    Calls ``anomaly_service.get_anomalies`` for each store — all detection
    logic (queue spike, conversion drop, dead zone, stale feed) runs inside
    the service.  This function only orchestrates and collects results.

    After running, calls all registered callbacks for stores with active
    anomalies.

    Args:
        conn:      Open aiosqlite connection.
        store_ids: List of store IDs to check. Defaults to all known stores
                   from ``config/stores.json``.

    Returns:
        ``DetectorRunResult`` with per-store anomaly responses.
    """
    global _latest_result

    if store_ids is None:
        store_ids = get_known_store_ids()

    ran_at = datetime.now(timezone.utc).isoformat()
    by_store: dict[str, AnomalyResponse] = {}
    errors: dict[str, str] = {}

    for sid in store_ids:
        zone_ids = get_zone_ids_for_store(sid)
        try:
            response = await ans.get_anomalies(
                conn=conn,
                store_id=sid,
                include_resolved=False,
                all_zone_ids=zone_ids,
                trace_id="",
            )
            by_store[sid] = response
        except Exception as exc:  # noqa: BLE001
            logger.error("Anomaly check failed for store %s: %s", sid, exc)
            errors[sid] = str(exc)

    total_active = sum(r.active_count for r in by_store.values())

    result = DetectorRunResult(
        ran_at=ran_at,
        stores_checked=len(store_ids),
        total_active=total_active,
        by_store=by_store,
        errors=errors,
    )
    _latest_result = result

    logger.info(
        "Anomaly detector run complete: stores=%d active=%d errors=%d",
        len(store_ids), total_active, len(errors),
    )

    # Fire callbacks for stores that have active anomalies
    for sid, response in by_store.items():
        if response.active_count > 0:
            for cb in _callbacks:
                try:
                    await cb(sid, response)
                except Exception as exc:  # noqa: BLE001
                    logger.error(
                        "Anomaly callback error for store %s: %s", sid, exc
                    )

    return result


def summarise(result: DetectorRunResult) -> dict:
    """
    Return a compact summary dict of a detector run result.

    Suitable for logging and for the dashboard health panel.

    Args:
        result: A completed ``DetectorRunResult``.

    Returns:
        Dict with ran_at, stores_checked, total_active, anomalies_by_type.
    """
    type_counts: dict[str, int] = {}
    for response in result.by_store.values():
        for item in response.anomalies:
            type_counts[item.anomaly_type] = (
                type_counts.get(item.anomaly_type, 0) + 1
            )

    return {
        "ran_at": result.ran_at,
        "stores_checked": result.stores_checked,
        "total_active": result.total_active,
        "anomalies_by_type": type_counts,
        "errors": result.errors,
    }
