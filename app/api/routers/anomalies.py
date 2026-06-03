"""
GET /stores/{store_id}/anomalies router.

Returns active (and optionally recently resolved) anomalies for a store.
Anomaly conditions are re-evaluated on every request — no stale cache.
"""

from __future__ import annotations

import logging

import aiosqlite
from fastapi import APIRouter, Depends, HTTPException, Query, status

from app.dependencies import (
    get_db_conn,
    get_trace_id,
    get_zone_ids_for_store,
    validate_store_id,
)
from app.models.anomalies import AnomalyResponse
from app.services import anomaly_service as ans

logger = logging.getLogger(__name__)

router = APIRouter(tags=["Analytics"])


@router.get(
    "/stores/{store_id}/anomalies",
    response_model=AnomalyResponse,
    status_code=status.HTTP_200_OK,
    summary="Get active store anomalies",
    description="""
Returns all currently active operational anomalies for a store.
Anomaly conditions are **re-evaluated on every request** — no caching.

### Anomaly types
| Type | Trigger | Severity |
|---|---|---|
| `BILLING_QUEUE_SPIKE` | Queue depth > 5 | WARN; > 10 → CRITICAL |
| `CONVERSION_DROP` | Today's rate < 80% of 7-day avg | WARN |
| `DEAD_ZONE` | No zone visits in 30 min | INFO |
| `STALE_FEED` | No events received in 10 min | WARN; > 30 min → CRITICAL |

### Empty response
An empty `anomalies` list with `active_count: 0` is a healthy response.

### Resolved anomalies
Pass `?include_resolved=true` to also return anomalies resolved in the last 24 hours.
    """,
    responses={
        200: {"description": "Anomaly list returned. Empty list = no active anomalies."},
        404: {"description": "Store not found."},
        503: {"description": "Database unavailable."},
    },
)
async def get_store_anomalies(
    store_id: str = Depends(validate_store_id),
    include_resolved: bool = Query(
        default=False,
        description="Include anomalies resolved in the last 24 hours.",
    ),
    conn: aiosqlite.Connection = Depends(get_db_conn),
    trace_id: str = Depends(get_trace_id),
) -> AnomalyResponse:
    """
    Run all anomaly checks and return the current anomaly state.

    Args:
        store_id:         Validated store identifier (path parameter).
        include_resolved: Include recently resolved anomalies if True.
        conn:             Shared aiosqlite connection (injected).
        trace_id:         Per-request trace ID (injected).

    Returns:
        AnomalyResponse with active (and optionally resolved) anomalies.

    Raises:
        HTTPException 503: Database error.
    """
    # Load zone IDs from layout so the dead-zone check knows all zones
    zone_ids = get_zone_ids_for_store(store_id)

    try:
        return await ans.get_anomalies(
            conn=conn,
            store_id=store_id,
            include_resolved=include_resolved,
            all_zone_ids=zone_ids,
            trace_id=trace_id,
        )
    except Exception as exc:
        logger.error(
            "Anomaly check failed store=%s [trace=%s]: %s",
            store_id, trace_id, exc, exc_info=True,
        )
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "error": "database_unavailable",
                "detail": "Failed to evaluate anomalies.",
                "trace_id": trace_id,
            },
        ) from exc
