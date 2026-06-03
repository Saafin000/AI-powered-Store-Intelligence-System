"""
GET /stores/{store_id}/heatmap router.

Returns zone visit frequency and average dwell time, normalised 0–100,
ready for grid heatmap rendering in the dashboard.
"""

from __future__ import annotations

import logging
from typing import Literal, Optional

import aiosqlite
from fastapi import APIRouter, Depends, HTTPException, Query, status

from app.dependencies import get_db_conn, get_trace_id, validate_store_id
from app.models.heatmap import HeatmapResponse
from app.services import metrics_service as ms

logger = logging.getLogger(__name__)

router = APIRouter(tags=["Analytics"])


@router.get(
    "/stores/{store_id}/heatmap",
    response_model=HeatmapResponse,
    status_code=status.HTTP_200_OK,
    summary="Get zone heatmap",
    description="""
Returns zone-level engagement data normalised to scores of **0–100**,
suitable for rendering as a colour-intensity grid in the dashboard.

### Scores
- **visit_score** — normalised visit frequency (highest-traffic zone = 100)
- **dwell_score** — normalised average dwell time
- **combined_score** — average of visit_score and dwell_score

### Normalisation
All scores are relative within this single response.
The zone with the most visits always scores 100.

### Dead zones
Zones with `visit_count = 0` in the window are flagged `is_dead_zone: true`
and score 0 on all dimensions.

### Data confidence
`data_confidence` is `LOW` when fewer than 20 sessions contributed.
    """,
    responses={
        200: {"description": "Heatmap computed successfully."},
        400: {"description": "Invalid date or window parameter."},
        404: {"description": "Store not found."},
        503: {"description": "Database unavailable."},
    },
)
async def get_store_heatmap(
    store_id: str = Depends(validate_store_id),
    window: Literal["today", "last_hour", "last_30min"] = Query(
        default="today",
        description="Time window: `today`, `last_hour`, or `last_30min`.",
    ),
    date: Optional[str] = Query(
        default=None,
        description="ISO date override for `today` window (YYYY-MM-DD).",
        pattern=r"^\d{4}-\d{2}-\d{2}$",
    ),
    conn: aiosqlite.Connection = Depends(get_db_conn),
    trace_id: str = Depends(get_trace_id),
) -> HeatmapResponse:
    """
    Compute and return the zone heatmap.

    Args:
        store_id: Validated store identifier (path parameter).
        window:   Time window mode.
        date:     ISO date override for ``today`` window.
        conn:     Shared aiosqlite connection (injected).
        trace_id: Per-request trace ID (injected).

    Returns:
        HeatmapResponse with per-zone normalised scores.

    Raises:
        HTTPException 400: Invalid date format.
        HTTPException 503: Database error.
    """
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
        return await ms.get_heatmap(
            conn=conn,
            store_id=store_id,
            window=window,
            date_str=date,
            trace_id=trace_id,
        )
    except Exception as exc:
        logger.error(
            "Heatmap query failed store=%s [trace=%s]: %s",
            store_id, trace_id, exc, exc_info=True,
        )
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "error": "database_unavailable",
                "detail": "Failed to compute heatmap.",
                "trace_id": trace_id,
            },
        ) from exc
