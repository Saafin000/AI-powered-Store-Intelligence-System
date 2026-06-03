"""
FastAPI middleware.

TraceIDMiddleware  — injects a UUID trace_id into request.state before
                     each request and emits a structured JSON log line
                     after the response is complete.

Structured log fields (per approved API contract):
  trace_id, timestamp, method, endpoint, store_id,
  status_code, latency_ms, event_count, accepted,
  rejected, error, source_ip
"""

from __future__ import annotations

import json
import logging
import time
import uuid
from typing import Callable

from fastapi import Request, Response
from starlette.middleware.base import BaseHTTPMiddleware

logger = logging.getLogger("store_intelligence.access")


class TraceIDMiddleware(BaseHTTPMiddleware):
    """
    Injects trace_id into request state and emits structured access logs.

    Every request gets a UUID v4 ``trace_id`` stored in
    ``request.state.trace_id``.  Route handlers retrieve it via
    the ``get_trace_id`` dependency and include it in responses.

    After the response is sent a single structured JSON line is written
    to the ``store_intelligence.access`` logger.
    """

    async def dispatch(self, request: Request, call_next: Callable) -> Response:
        """
        Process the request, inject trace_id, and log the outcome.

        Args:
            request:   Incoming FastAPI Request.
            call_next: Next middleware or route handler.

        Returns:
            The HTTP Response.
        """
        # Inject trace_id before any handler sees the request
        trace_id = str(uuid.uuid4())
        request.state.trace_id = trace_id

        start = time.monotonic()
        status_code = 500
        error: str | None = None

        try:
            response: Response = await call_next(request)
            status_code = response.status_code
        except Exception as exc:  # noqa: BLE001
            error = str(exc)
            # Re-raise so FastAPI exception handlers deal with it
            raise
        finally:
            latency_ms = round((time.monotonic() - start) * 1000, 2)

            # Extract store_id from path if present
            path_params = request.path_params
            store_id: str | None = path_params.get("store_id")

            # Extract ingest-specific fields from request state (set by router)
            event_count: int | None = getattr(request.state, "event_count", None)
            accepted: int | None = getattr(request.state, "accepted", None)
            rejected: int | None = getattr(request.state, "rejected", None)

            log_record = {
                "trace_id":    trace_id,
                "timestamp":   time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "method":      request.method,
                "endpoint":    request.url.path,
                "store_id":    store_id,
                "status_code": status_code,
                "latency_ms":  latency_ms,
                "event_count": event_count,
                "accepted":    accepted,
                "rejected":    rejected,
                "error":       error,
                "source_ip":   _get_client_ip(request),
            }

            logger.info(json.dumps(log_record))

        return response


def _get_client_ip(request: Request) -> str:
    """
    Extract the real client IP, respecting X-Forwarded-For if present.

    Args:
        request: Incoming FastAPI Request.

    Returns:
        IP address string.
    """
    forwarded_for = request.headers.get("X-Forwarded-For")
    if forwarded_for:
        return forwarded_for.split(",")[0].strip()
    if request.client:
        return request.client.host
    return "unknown"
