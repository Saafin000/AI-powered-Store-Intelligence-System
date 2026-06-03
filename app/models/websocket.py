"""
Pydantic v2 schemas for WebSocket messages.

The server pushes two message types to connected dashboard clients:

MetricsUpdateMessage — sent whenever new events are ingested for a store.
HeartbeatMessage     — sent every 30 seconds when no new events arrive.
WebSocketErrorMessage — sent before closing the connection on error.

All messages include ``type`` as the discriminator so the dashboard client
can route them correctly without conditional parsing.
"""

from __future__ import annotations

from typing import Annotated, List, Literal, Optional, Union

from pydantic import BaseModel, Field

from app.models.anomalies import AnomalyTypeStr


class MetricsUpdateMessage(BaseModel):
    """
    Pushed to dashboard clients after each successful ingest for the store.

    Contains a lightweight snapshot of current-window metrics —
    not the full MetricsResponse, to keep WebSocket payload small.
    Full detail is always available via the REST endpoint.
    """

    type: Literal["METRICS_UPDATE"] = "METRICS_UPDATE"
    store_id: str = Field(..., description="Store this update belongs to.")
    timestamp: str = Field(..., description="ISO-8601 UTC when this snapshot was computed.")

    # Core KPIs
    unique_visitors: int = Field(..., ge=0)
    active_visitors: int = Field(..., ge=0)
    conversion_rate: float = Field(..., ge=0.0, le=100.0)
    queue_depth: int = Field(..., ge=0)
    abandonment_rate: float = Field(..., ge=0.0, le=100.0)

    # Anomaly summary (avoids a second HTTP round-trip for the dashboard)
    active_anomalies: int = Field(..., ge=0, description="Count of active anomalies.")
    anomaly_types: List[AnomalyTypeStr] = Field(
        default_factory=list,
        description="Types of currently active anomalies.",
    )

    model_config = {"extra": "forbid"}


class HeartbeatMessage(BaseModel):
    """
    Sent every 30 seconds when no new events have arrived for the store.

    Keeps the WebSocket connection alive and confirms the server is still
    watching this store's feed.
    """

    type: Literal["HEARTBEAT"] = "HEARTBEAT"
    store_id: str = Field(..., description="Store being monitored.")
    timestamp: str = Field(..., description="ISO-8601 UTC of this heartbeat.")
    status: Literal["LIVE", "STALE", "NO_DATA"] = Field(
        ..., description="Current feed status for this store."
    )

    model_config = {"extra": "forbid"}


class WebSocketErrorMessage(BaseModel):
    """
    Sent to the client immediately before the connection is closed on error.

    After receiving this message the client should not expect further messages
    on this connection and should attempt reconnection with back-off.
    """

    type: Literal["ERROR"] = "ERROR"
    code: str = Field(
        ...,
        description="Short error code, e.g. 'STORE_NOT_FOUND' | 'DB_UNAVAILABLE'.",
    )
    detail: Optional[str] = Field(
        default=None, description="Human-readable explanation."
    )

    model_config = {"extra": "forbid"}


# Discriminated union for outbound WS messages (server → client)
AnyWebSocketMessage = Annotated[
    Union[MetricsUpdateMessage, HeartbeatMessage, WebSocketErrorMessage],
    Field(discriminator="type"),
]
"""
Discriminated union of all server-to-client WebSocket message types.
The ``type`` field routes each message to the correct model.
"""
