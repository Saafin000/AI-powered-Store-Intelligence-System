"""
GET /health router.

System-wide health check. Always returns HTTP 200 — even when the DB
is unavailable.  The ``status`` field in the body communicates actual
health to the caller and to load balancers.
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, status

from app.dependencies import get_known_store_ids, get_trace_id
from app.models.health import HealthResponse
from app.services import dashboard_service as ds

logger = logging.getLogger(__name__)

router = APIRouter(tags=["System"])


@router.get(
    "/health",
    response_model=HealthResponse,
    status_code=status.HTTP_200_OK,
    summary="System health check",
    description="""
Returns the operational health of the Store Intelligence API.

### Always HTTP 200
This endpoint returns **HTTP 200 even when degraded or unhealthy**.
The `status` field communicates the actual state:

| status | meaning |
|---|---|
| `healthy` | DB connected, all store feeds LIVE |
| `degraded` | DB connected, at least one store feed STALE or NO_DATA |
| `unhealthy` | DB unavailable |

This design is intentional — a 503 from `/health` would cause container
orchestrators to restart the pod, which is not the right response to a
temporary database outage.

### Per-store feed status
Each store in `stores[]` has a `feed_status`:
- `LIVE` — last event received < 10 minutes ago
- `STALE` — last event received ≥ 10 minutes ago
- `NO_DATA` — no events ever received for this store

### On-call use
Use this endpoint first when investigating incidents.
`STALE_FEED` on a store indicates a pipeline or camera issue.
`unhealthy` status indicates a database issue.
    """,
    responses={
        200: {"description": "Health status returned — inspect the `status` field."},
    },
)
async def get_health(
    trace_id: str = Depends(get_trace_id),
) -> HealthResponse:
    """
    Return the current system health status.

    Does not depend on an active DB connection — safe to call at any time.
    If the DB is unavailable, returns ``status="unhealthy"`` with an empty
    ``stores`` list rather than raising an error.

    Args:
        trace_id: Per-request trace ID (injected).

    Returns:
        HealthResponse — always populated, never raises 5xx.
    """
    known_stores = get_known_store_ids()
    # dashboard_service handles DB failures internally and always returns a response
    return await ds.build_health_response(
        known_store_ids=known_stores,
        trace_id=trace_id,
    )
