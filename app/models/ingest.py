"""
Pydantic v2 schemas for the POST /events/ingest endpoint.

IngestBatch  — request body (up to 500 events, discriminated union).
IngestError  — per-event error detail in the response.
IngestResponse — response body (accepted / rejected / duplicate counts).
"""

from __future__ import annotations

from typing import List, Literal, Optional

from pydantic import BaseModel, Field, field_validator

from app.models.events import AnyEvent


class IngestBatch(BaseModel):
    """
    Request body for POST /events/ingest.

    Accepts a batch of 1–500 events in the ``events`` list.
    Each element is routed to the correct event model via the
    ``event_type`` discriminator.

    ``source`` identifies who is sending the batch:
    - ``"pipeline"`` — the live detection pipeline
    - ``"replay"``   — re-playing a previously generated JSONL file
    - ``"test"``     — automated test suite
    """

    source: Literal["pipeline", "replay", "test"] = Field(
        default="pipeline",
        description="Originator of this batch.",
    )
    events: List[AnyEvent] = Field(
        ...,
        min_length=1,
        max_length=500,
        description="1–500 structured events. Each routed by event_type.",
    )

    model_config = {"extra": "forbid"}

    @field_validator("events")
    @classmethod
    def validate_batch_not_empty(cls, v: List[AnyEvent]) -> List[AnyEvent]:
        """Redundant guard — Pydantic min_length covers this, but kept explicit."""
        if len(v) == 0:
            raise ValueError("events list must not be empty.")
        return v


class IngestError(BaseModel):
    """
    Details for a single event that failed validation or processing.

    Included in ``IngestResponse.errors`` when ``rejected > 0``.
    """

    event_id: str = Field(
        ...,
        description="event_id of the rejected event, or 'unknown' if it was malformed.",
    )
    reason: str = Field(..., description="Human-readable explanation of the failure.")
    field: Optional[str] = Field(
        default=None,
        description="Which field caused the rejection (if known).",
    )

    model_config = {"extra": "forbid"}


class IngestResponse(BaseModel):
    """
    Response body for POST /events/ingest.

    HTTP 200 is returned for partial or full success.
    ``accepted + rejected + duplicates`` == total events submitted.

    Sending the same batch twice is safe:
    second call returns ``accepted=0, duplicates=N``.
    """

    accepted: int = Field(..., ge=0, description="Events successfully stored.")
    rejected: int = Field(..., ge=0, description="Events that failed validation or processing.")
    duplicates: int = Field(..., ge=0, description="Events already in DB — not an error.")
    errors: List[IngestError] = Field(
        default_factory=list,
        description="Per-event error details when rejected > 0.",
    )
    trace_id: str = Field(..., description="UUID for this request, use for log correlation.")
    ingested_at: str = Field(..., description="ISO-8601 UTC server timestamp of this ingest call.")

    model_config = {"extra": "forbid"}
