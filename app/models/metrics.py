"""
Pydantic v2 response schemas for GET /stores/{store_id}/metrics.

ZoneDwellMetric  — per-zone dwell breakdown inside MetricsResponse.
MetricsResponse  — full response body.
"""

from __future__ import annotations

from typing import List, Literal, Optional

from pydantic import BaseModel, Field


class ZoneDwellMetric(BaseModel):
    """Dwell statistics for a single zone within a metrics response."""

    zone_id: str = Field(..., description="Zone identifier.")
    zone_name: str = Field(..., description="Human-readable zone label.")
    zone_type: str = Field(..., description="SHELF | DISPLAY | BILLING | ENTRY")
    avg_dwell_seconds: float = Field(..., ge=0.0, description="Average dwell time in seconds.")
    visit_count: int = Field(..., ge=0, description="Number of zone visits in the window.")

    model_config = {"extra": "forbid"}


class MetricsResponse(BaseModel):
    """
    Response body for GET /stores/{store_id}/metrics.

    All counts are customer-only (is_staff=False excluded).
    Zero-visitor stores return 0 for all numeric fields — never null.
    ``data_confidence`` is LOW when fewer than 20 sessions contributed.
    """

    store_id: str = Field(..., description="The store this metric set belongs to.")
    date: str = Field(..., description="ISO date (YYYY-MM-DD) this response covers.")
    window: Literal["today", "last_hour", "last_30min"] = Field(
        ..., description="Time window used for computation."
    )
    computed_at: str = Field(..., description="ISO-8601 UTC timestamp of computation.")

    # Core KPIs
    unique_visitors: int = Field(..., ge=0, description="Unique customer sessions (re-entries not double-counted).")
    active_visitors: int = Field(..., ge=0, description="Customers currently inside (no EXIT yet).")
    conversion_rate: float = Field(..., ge=0.0, le=100.0, description="Conversion rate as percentage 0–100.")
    converted_count: int = Field(..., ge=0, description="Sessions with a confirmed POS transaction match.")
    avg_dwell_seconds: float = Field(..., ge=0.0, description="Average dwell across all zones.")
    queue_depth: int = Field(..., ge=0, description="Current live billing queue depth.")
    abandonment_rate: float = Field(..., ge=0.0, le=100.0, description="Billing queue abandonment rate as percentage.")

    # Zone breakdown
    dwell_by_zone: List[ZoneDwellMetric] = Field(
        default_factory=list,
        description="Per-zone dwell breakdown.",
    )

    # Quality signal
    data_confidence: Literal["HIGH", "LOW"] = Field(
        ...,
        description="LOW if fewer than 20 sessions contributed to this window.",
    )

    trace_id: str = Field(..., description="Request trace ID for log correlation.")

    model_config = {"extra": "forbid"}
