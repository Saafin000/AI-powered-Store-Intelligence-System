"""
Pydantic v2 response schema for GET /health.

StoreHealthItem  — per-store feed freshness.
DatabaseHealth   — DB connectivity and latency.
HealthResponse   — full health response body.
"""

from __future__ import annotations

from typing import List, Literal, Optional

from pydantic import BaseModel, Field


class DatabaseHealth(BaseModel):
    """
    Result of the lightweight DB ping executed on every /health call.

    ``response_ms`` is 0.0 when the DB is unavailable (no meaningful latency).
    ``error`` is null when connected.
    """

    status: Literal["connected", "unavailable"] = Field(
        ..., description="Current DB connectivity status."
    )
    response_ms: float = Field(
        ..., ge=0.0, description="Round-trip DB ping latency in milliseconds."
    )
    error: Optional[str] = Field(
        default=None, description="Error message when unavailable; null when connected."
    )

    model_config = {"extra": "forbid"}


class StoreHealthItem(BaseModel):
    """
    Feed freshness for a single store.

    ``feed_status`` rules:
    - LIVE     — last event received < STALE_FEED_WARN_MINUTES ago
    - STALE    — last event received ≥ STALE_FEED_WARN_MINUTES ago
    - NO_DATA  — no events ever received for this store
    """

    store_id: str = Field(..., description="Store identifier.")
    last_event_at: Optional[str] = Field(
        default=None,
        description="ISO-8601 UTC of last ingested event. Null if no events received.",
    )
    minutes_since_last: Optional[float] = Field(
        default=None,
        ge=0.0,
        description="Minutes elapsed since last event. Null if no events received.",
    )
    feed_status: Literal["LIVE", "STALE", "NO_DATA"] = Field(
        ..., description="Feed freshness classification."
    )

    model_config = {"extra": "forbid"}


class HealthResponse(BaseModel):
    """
    Response body for GET /health.

    Always returns HTTP 200 — even when the system is degraded or unhealthy.
    The ``status`` field communicates actual health to the caller.

    Status logic:
    - ``healthy``   — DB connected AND all store feeds LIVE
    - ``degraded``  — DB connected AND at least one store feed STALE or NO_DATA
    - ``unhealthy`` — DB unavailable

    This endpoint must always respond, even if the DB is down.
    In that case ``stores`` will be empty and ``status`` will be ``unhealthy``.
    """

    status: Literal["healthy", "degraded", "unhealthy"] = Field(
        ..., description="Overall system health."
    )
    timestamp: str = Field(..., description="ISO-8601 UTC server time at response generation.")
    version: str = Field(..., description="API version string.")
    uptime_seconds: int = Field(..., ge=0, description="Seconds since the API process started.")

    database: DatabaseHealth = Field(..., description="Database connectivity details.")

    stores: List[StoreHealthItem] = Field(
        default_factory=list,
        description="Per-store feed freshness. Empty if DB is unavailable.",
    )

    total_events_ingested: int = Field(
        ..., ge=0, description="Lifetime count of events stored in the DB."
    )
    trace_id: str = Field(..., description="Request trace ID.")

    model_config = {"extra": "forbid"}
