"""
Pydantic v2 response schemas for GET /stores/{store_id}/anomalies.

AnomalyItem      — a single active or resolved anomaly.
AnomalyResponse  — full response body.
"""

from __future__ import annotations

from typing import List, Literal, Optional

from pydantic import BaseModel, Field


AnomalyTypeStr = Literal[
    "BILLING_QUEUE_SPIKE",
    "CONVERSION_DROP",
    "DEAD_ZONE",
    "STALE_FEED",
]

SeverityStr = Literal["INFO", "WARN", "CRITICAL"]


class AnomalyItem(BaseModel):
    """
    A single anomaly — active or recently resolved.

    ``is_active=True`` means the condition still exists now.
    ``resolved_at`` is set when the condition clears.

    ``metric_value`` is the observed value that triggered the anomaly
    (e.g. queue_depth=8).  ``threshold_value`` is what was configured
    (e.g. 5 for WARN).

    ``suggested_action`` is a plain-English string for the operator.
    """

    anomaly_id: str = Field(..., description="UUID v4 identifier for this anomaly instance.")
    anomaly_type: AnomalyTypeStr = Field(..., description="Type of anomaly.")
    severity: SeverityStr = Field(..., description="INFO | WARN | CRITICAL.")
    detected_at: str = Field(..., description="ISO-8601 UTC when the anomaly was first detected.")
    resolved_at: Optional[str] = Field(default=None, description="ISO-8601 UTC when resolved; null if still active.")
    is_active: bool = Field(..., description="True if the anomaly condition still holds.")

    # Context
    zone_id: Optional[str] = Field(default=None, description="Relevant zone for DEAD_ZONE anomalies; null for store-level.")
    zone_name: Optional[str] = Field(default=None, description="Human-readable zone label.")
    metric_value: Optional[float] = Field(default=None, description="Observed metric value that triggered detection.")
    threshold_value: Optional[float] = Field(default=None, description="Configured threshold that was breached.")

    # Human-readable
    description: str = Field(..., description="Plain English description of what was detected.")
    suggested_action: str = Field(..., description="Recommended action for store operator.")

    model_config = {"extra": "forbid"}


class AnomalyResponse(BaseModel):
    """
    Response body for GET /stores/{store_id}/anomalies.

    ``anomalies`` contains active anomalies by default.
    When ``include_resolved=true`` is passed, the last 24h of resolved
    anomalies are appended with ``is_active=False``.

    An empty list with ``active_count=0`` is a valid, healthy response.
    """

    store_id: str = Field(..., description="Store this anomaly list belongs to.")
    computed_at: str = Field(..., description="ISO-8601 UTC timestamp of computation.")
    active_count: int = Field(..., ge=0, description="Number of currently active anomalies.")
    anomalies: List[AnomalyItem] = Field(
        default_factory=list,
        description="Anomaly list. Active anomalies first, then resolved (if requested).",
    )
    trace_id: str = Field(..., description="Request trace ID.")

    model_config = {"extra": "forbid"}
