"""
Pydantic v2 response schemas for GET /stores/{store_id}/funnel.

FunnelStage       — one stage in the conversion funnel.
FunnelSummary     — computed drop-off percentages between stages.
FunnelResponse    — complete funnel response body.
"""

from __future__ import annotations

from typing import List, Literal

from pydantic import BaseModel, Field


class FunnelStage(BaseModel):
    """
    A single stage in the conversion funnel.

    Counts are session-level, not raw event counts.
    A re-entry visitor is counted once at ENTRY stage (original session only).
    """

    stage: Literal["ENTRY", "ZONE_VISIT", "BILLING_QUEUE", "PURCHASE"] = Field(
        ..., description="Funnel stage identifier."
    )
    stage_label: str = Field(..., description="Human-readable label, e.g. 'Entered Store'.")
    count: int = Field(..., ge=0, description="Number of sessions that reached this stage.")
    pct_of_entry: float = Field(
        ...,
        ge=0.0,
        le=100.0,
        description="Percentage of total entry sessions (count / entry_count * 100).",
    )
    drop_off_pct: float = Field(
        ...,
        ge=0.0,
        le=100.0,
        description="Percentage lost from the previous stage. 0.0 for ENTRY stage.",
    )

    model_config = {"extra": "forbid"}


class FunnelSummary(BaseModel):
    """
    High-level drop-off percentages between major funnel transitions.

    Each value is the % of sessions lost at that stage transition.
    """

    entry_to_zone_loss: float = Field(
        ...,
        ge=0.0,
        le=100.0,
        description="% who entered but never visited a floor zone.",
    )
    zone_to_billing_loss: float = Field(
        ...,
        ge=0.0,
        le=100.0,
        description="% who visited zones but skipped billing.",
    )
    billing_to_purchase_loss: float = Field(
        ...,
        ge=0.0,
        le=100.0,
        description="% who queued but abandoned without purchasing.",
    )

    model_config = {"extra": "forbid"}


class FunnelResponse(BaseModel):
    """
    Response body for GET /stores/{store_id}/funnel.

    Funnel counts must be monotonically non-increasing:
    ENTRY ≥ ZONE_VISIT ≥ BILLING_QUEUE ≥ PURCHASE.

    If a data anomaly would produce an increasing count, the service clamps
    and logs a warning.
    """

    store_id: str = Field(..., description="Store this funnel belongs to.")
    date: str = Field(..., description="ISO date (YYYY-MM-DD) this funnel covers.")
    computed_at: str = Field(..., description="ISO-8601 UTC timestamp of computation.")

    funnel: List[FunnelStage] = Field(
        ...,
        min_length=4,
        max_length=4,
        description="Four funnel stages in order.",
    )
    summary: FunnelSummary = Field(..., description="High-level drop-off summary.")
    session_count: int = Field(
        ...,
        ge=0,
        description="Total unique sessions used as the funnel base (same as ENTRY count).",
    )
    trace_id: str = Field(..., description="Request trace ID.")

    model_config = {"extra": "forbid"}
