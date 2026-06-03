"""
GET /stores/{store_id}/metrics router.

Returns real-time store KPIs for a given time window.
All metrics exclude staff.  Zero-visitor stores return all-zero values.
"""

from __future__ import annotations

import logging
from typing import Literal, Optional

import aiosqlite
from fastapi import APIRouter, Depends, HTTPException, Query, status

from app.dependencies import get_db_conn, get_trace_id, validate_store_id
from app.models.metrics import MetricsResponse
from app.services import metrics_service as ms

logger = logging.getLogger(__name__)

router = APIRouter(tags=["Analytics"])


@router.get(
    "/stores/{store_id}/metrics",
    response_model=MetricsResponse,
    status_code=status.HTTP_200_OK,
    summary="Get real-time store metrics",
    description="""
Returns current store KPIs for the requested time window.

### Metrics returned
- **unique_visitors** — unique customer sessions (re-entries not double-counted)
- **active_visitors** — customers currently inside the store
- **conversion_rate** — % of sessions with a matched POS transaction
- **avg_dwell_seconds** — average zone dwell across all sessions
- **queue_depth** — current live billing queue depth
- **abandonment_rate** — % of billing queue joins that abandoned
- **dwell_by_zone** — per-zone breakdown

### Data confidence
`data_confidence` is `LOW` when fewer than 20 sessions contributed to the window.
All values are zero (never null) for stores with no traffic.
    """,
    responses={
        200: {"description": "Metrics computed successfully."},
        400: {"description": "Invalid date or window parameter."},
        404: {"description": "Store not found."},
        503: {"description": "Database unavailable."},
    },
)
async def get_store_metrics(
    store_id: str = Depends(validate_store_id),
    window: Literal["today", "last_hour", "last_30min"] = Query(
        default="today",
        description="Time window: `today` (midnight–now), `last_hour`, or `last_30min`.",
    ),
    date: Optional[str] = Query(
        default=None,
        description="ISO date override for `today` window (YYYY-MM-DD). Defaults to today UTC.",
        pattern=r"^\d{4}-\d{2}-\d{2}$",
    ),
    conn: aiosqlite.Connection = Depends(get_db_conn),
    trace_id: str = Depends(get_trace_id),
) -> MetricsResponse:
    """
    Compute and return real-time store metrics.

    Args:
        store_id: Validated store identifier (path parameter).
        window:   Time window mode.
        date:     ISO date override for ``today`` window.
        conn:     Shared aiosqlite connection (injected).
        trace_id: Per-request trace ID (injected).

    Returns:
        MetricsResponse with all KPIs populated.

    Raises:
        HTTPException 400: Invalid date format.
        HTTPException 503: Database error.
    """
    # Validate date format if provided
    if date:
        try:
            from datetime import datetime
            datetime.strptime(date, "%Y-%m-%d")
        except ValueError:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail={
                    "error": "invalid_date",
                    "detail": f"Date '{date}' is not a valid YYYY-MM-DD date.",
                    "trace_id": trace_id,
                },
            )

    try:
        return await ms.get_metrics(
            conn=conn,
            store_id=store_id,
            window=window,
            date_str=date,
            trace_id=trace_id,
        )
    except Exception as exc:
        logger.error(
            "Metrics query failed store=%s [trace=%s]: %s",
            store_id, trace_id, exc, exc_info=True,
        )
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "error": "database_unavailable",
                "detail": "Failed to compute metrics.",
                "trace_id": trace_id,
            },
        ) from exc
