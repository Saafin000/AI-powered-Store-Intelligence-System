"""
Pydantic v2 response schemas for GET /stores/{store_id}/heatmap.

ZoneScore        — per-zone normalised scores (0–100).
NormalisationBasis — the max values used for normalisation.
HeatmapResponse  — complete heatmap response body.
"""

from __future__ import annotations

from typing import List, Literal, Optional

from pydantic import BaseModel, Field


class ZoneScore(BaseModel):
    """
    Heatmap data for a single zone.

    ``visit_score`` and ``dwell_score`` are both normalised 0–100 relative
    to the most-visited / longest-dwell zone in the same response.
    ``combined_score`` is their average — used for colour intensity in the UI.
    ``is_dead_zone`` is True when visit_count == 0 in the requested window.
    """

    zone_id: str = Field(..., description="Zone identifier.")
    zone_name: str = Field(..., description="Human-readable zone label.")
    zone_type: str = Field(..., description="SHELF | DISPLAY | BILLING | ENTRY")

    # Raw values
    visit_count: int = Field(..., ge=0, description="Raw visit count in the window.")
    avg_dwell_seconds: float = Field(..., ge=0.0, description="Raw average dwell in seconds.")

    # Normalised scores 0–100
    visit_score: int = Field(..., ge=0, le=100, description="Visit frequency normalised 0–100.")
    dwell_score: int = Field(..., ge=0, le=100, description="Avg dwell normalised 0–100.")
    combined_score: int = Field(..., ge=0, le=100, description="(visit_score + dwell_score) / 2.")

    is_dead_zone: bool = Field(
        default=False,
        description="True if this zone received zero visits in the window.",
    )

    model_config = {"extra": "forbid"}


class NormalisationBasis(BaseModel):
    """
    The maximum values used to normalise scores across zones.

    Included in the response so the dashboard can display raw values
    and compute inverse-normalisation if needed.
    """

    max_visit_count: int = Field(..., ge=0)
    max_avg_dwell_seconds: float = Field(..., ge=0.0)

    model_config = {"extra": "forbid"}


class HeatmapResponse(BaseModel):
    """
    Response body for GET /stores/{store_id}/heatmap.

    All scores are relative within this response — the highest-traffic zone
    always scores 100.  A store with only one zone returns score=100 for it.
    ``data_confidence`` is LOW when fewer than 20 sessions contributed.
    """

    store_id: str = Field(..., description="Store this heatmap belongs to.")
    date: str = Field(..., description="ISO date (YYYY-MM-DD) this heatmap covers.")
    window: Literal["today", "last_hour", "last_30min"] = Field(
        ..., description="Time window used for computation."
    )
    computed_at: str = Field(..., description="ISO-8601 UTC timestamp of computation.")

    zones: List[ZoneScore] = Field(
        default_factory=list,
        description="Per-zone heatmap scores.",
    )

    data_confidence: Literal["HIGH", "LOW"] = Field(
        ...,
        description="LOW if fewer than 20 sessions contributed.",
    )
    normalisation_basis: NormalisationBasis = Field(
        ...,
        description="Max values used for normalisation.",
    )
    trace_id: str = Field(..., description="Request trace ID.")

    model_config = {"extra": "forbid"}
