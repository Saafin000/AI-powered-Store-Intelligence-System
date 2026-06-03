"""
GET /stores/{store_id}/funnel router.

Returns the conversion funnel broken into four stages with counts
and drop-off percentages.  The session is the unit — re-entries do
not double-count a visitor.
"""

from __future__ import annotations

import logging
from typing import Optional

import aiosqlite
from fastapi import APIRouter, Depends, HTTPException, Query, status

from app.dependencies import get_db_conn, get_trace_id, validate_store_id
from app.models.funnel import FunnelResponse
from app.services import metrics_service as ms

logger = logging.getLogger(__name__)

router = APIRouter(tags=["Analytics"])


@router.get(
    "/stores/{store_id}/funnel",
    response_model=FunnelResponse,
    status_code=status.HTTP_200_OK,
    summary="Get conversion funnel",
    description="""
Returns the four-stage conversion funnel for a store on a given date.

### Funnel stages
1. **ENTRY** — visitors who entered the store
2. **ZONE_VISIT** — visitors who browsed at least one floor zone
3. **BILLING_QUEUE** — visitors who joined the billing queue
4. **PURCHASE** — visitors with a matched POS transaction

### Session deduplication
Each stage uses **session** counts, not raw event counts.
A visitor who left and re-entered is counted **once** at ENTRY
(using the original session).

### Drop-off
`drop_off_pct` is the percentage of entry sessions lost at each stage transition.
Funnel counts are guaranteed monotonically non-increasing.
    """,
    responses={
        200: {"description": "Funnel computed successfully."},
        400: {"description": "Invalid date parameter."},
        404: {"description": "Store not found."},
        503: {"description": "Database unavailable."},
    },
)
async def get_store_funnel(
    store_id: str = Depends(validate_store_id),
    date: Optional[str] = Query(
        default=None,
        description="ISO date (YYYY-MM-DD). Defaults to today UTC.",
        pattern=r"^\d{4}-\d{2}-\d{2}$",
    ),
    conn: aiosqlite.Connection = Depends(get_db_conn),
    trace_id: str = Depends(get_trace_id),
) -> FunnelResponse:
    """
    Compute and return the store conversion funnel.

    Args:
        store_id: Validated store identifier (path parameter).
        date:     ISO date for which to compute the funnel.
        conn:     Shared aiosqlite connection (injected).
        trace_id: Per-request trace ID (injected).

    Returns:
        FunnelResponse with four stages and summary drop-off percentages.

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
        return await ms.get_funnel(
            conn=conn,
            store_id=store_id,
            date_str=date,
            trace_id=trace_id,
        )
    except Exception as exc:
        logger.error(
            "Funnel query failed store=%s [trace=%s]: %s",
            store_id, trace_id, exc, exc_info=True,
        )
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "error": "database_unavailable",
                "detail": "Failed to compute funnel.",
                "trace_id": trace_id,
            },
        ) from exc
