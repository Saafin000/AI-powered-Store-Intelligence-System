"""
POST /events/ingest router.

Accepts batches of up to 500 structured CCTV events from the detection
pipeline.  Validates, deduplicates, and persists each event, then drives
session lifecycle and POS correlation.

Idempotent: sending the same batch twice produces the same DB state.
Partial-success: one malformed event does not reject the whole batch.
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone

import aiosqlite
from fastapi import APIRouter, Depends, HTTPException, Request, status

from app.dependencies import get_db_conn, get_trace_id
from app.models.ingest import IngestBatch, IngestError, IngestResponse
from app.services import event_ingestion_service as eis

logger = logging.getLogger(__name__)

router = APIRouter(tags=["Ingest"])


@router.post(
    "/events/ingest",
    response_model=IngestResponse,
    status_code=status.HTTP_200_OK,
    summary="Ingest a batch of pipeline events",
    description="""
Accepts a batch of **1–500** structured events emitted by the CCTV detection pipeline.

### Behaviour
- Each event is validated independently — one bad event does **not** reject the whole batch.
- Already-seen `event_id` values are silently skipped (idempotent by primary key).
- Session lifecycle and POS correlation are triggered automatically.

### Response
`accepted + rejected + duplicates` always equals the total events submitted.

Calling this endpoint twice with the same payload is safe:
the second call returns `accepted=0, duplicates=N`.
    """,
    responses={
        200: {"description": "Partial or full success — inspect accepted/rejected counts."},
        400: {"description": "Malformed request body or batch size violation."},
        422: {"description": "Pydantic schema validation error."},
        503: {"description": "Database unavailable."},
    },
)
async def ingest_events(
    request: Request,
    payload: IngestBatch,
    conn: aiosqlite.Connection = Depends(get_db_conn),
    trace_id: str = Depends(get_trace_id),
) -> IngestResponse:
    """
    Ingest a batch of events from the detection pipeline.

    Args:
        request:  FastAPI Request (used to stamp ingest metadata on state).
        payload:  Validated IngestBatch with 1–500 events.
        conn:     Shared aiosqlite connection (injected).
        trace_id: Per-request UUID for log correlation (injected).

    Returns:
        IngestResponse with accepted / rejected / duplicate counts.
    """
    now_iso = datetime.now(timezone.utc).isoformat()

    # Serialise each Pydantic event model to a plain dict for the service layer.
    # model_dump() uses Python-native types (bool, not int) — the query layer
    # converts booleans to integers before SQLite insertion.
    events_dicts = [e.model_dump() for e in payload.events]

    try:
        result = await eis.ingest_events(conn, events_dicts)
    except Exception as exc:
        logger.error("Ingest failed [trace=%s]: %s", trace_id, exc, exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "error": "database_unavailable",
                "detail": "Failed to persist events. Database may be unavailable.",
                "trace_id": trace_id,
            },
        ) from exc

    # Stamp counts on request.state so the middleware access log can read them
    request.state.event_count = len(events_dicts)
    request.state.accepted = result.accepted
    request.state.rejected = result.rejected

    errors = [
        IngestError(
            event_id=e.get("event_id", "unknown"),
            reason=e.get("reason", "unknown error"),
            field=e.get("field"),
        )
        for e in result.errors
    ]

    return IngestResponse(
        accepted=result.accepted,
        rejected=result.rejected,
        duplicates=result.duplicates,
        errors=errors,
        trace_id=trace_id,
        ingested_at=now_iso,
    )
