"""
Metrics service — computes all store KPIs for the metrics, funnel, and
heatmap endpoints.

Responsibilities
----------------
- Resolve the correct time window (today / last_hour / last_30min).
- Call query-layer functions for each KPI.
- Assemble Pydantic response models (MetricsResponse, FunnelResponse,
  HeatmapResponse).
- Apply the data_confidence LOW flag when < 20 sessions in window.
- Normalise heatmap scores 0–100.

No SQL is written here.  All DB access goes through:
- app.database.queries.metrics
- app.database.queries.funnel
- app.database.queries.heatmap
- app.database.queries.sessions  (active visitor count)

Dependencies
------------
- app.database.queries.metrics
- app.database.queries.funnel
- app.database.queries.heatmap
- app.database.queries.sessions
- app.models.metrics   (MetricsResponse, ZoneDwellMetric)
- app.models.funnel    (FunnelResponse, FunnelStage, FunnelSummary)
- app.models.heatmap   (HeatmapResponse, ZoneScore, NormalisationBasis)
- app.config           (LOW_CONFIDENCE threshold)
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Literal, Optional

import aiosqlite

from app.config import settings
from app.database.queries import funnel as funnel_q
from app.database.queries import heatmap as heatmap_q
from app.database.queries import metrics as metrics_q
from app.database.queries import sessions as sessions_q
from app.models.funnel import FunnelResponse, FunnelStage, FunnelSummary
from app.models.heatmap import HeatmapResponse, NormalisationBasis, ZoneScore
from app.models.metrics import MetricsResponse, ZoneDwellMetric

logger = logging.getLogger(__name__)

WindowMode = Literal["today", "last_hour", "last_30min"]


# ---------------------------------------------------------------------------#
# Window helpers
# ---------------------------------------------------------------------------#

def _window_bounds(
    mode: WindowMode,
    date_str: Optional[str] = None,
) -> tuple[str, Optional[str]]:
    """
    Return (since_timestamp, until_timestamp) ISO-8601 UTC strings for a window.

    For ``"today"`` mode the window covers from midnight UTC of ``date_str``
    to end of day (until_timestamp=None means up to now).
    For ``"last_hour"`` and ``"last_30min"`` the window is a rolling look-back
    from now regardless of ``date_str``.

    Args:
        mode:     Window mode string.
        date_str: ISO date string "YYYY-MM-DD". Defaults to today UTC.

    Returns:
        Tuple of (since_iso, until_iso_or_None).
    """
    now = datetime.now(timezone.utc)

    if mode == "last_30min":
        return (now - timedelta(minutes=30)).isoformat(), None

    if mode == "last_hour":
        return (now - timedelta(hours=1)).isoformat(), None

    # "today" — midnight-to-now for the given date
    if date_str:
        try:
            target_date = datetime.strptime(date_str, "%Y-%m-%d").replace(
                tzinfo=timezone.utc
            )
        except ValueError:
            target_date = now.replace(hour=0, minute=0, second=0, microsecond=0)
    else:
        target_date = now.replace(hour=0, minute=0, second=0, microsecond=0)

    since = target_date.isoformat()
    # until = end of target day (23:59:59)
    until = (target_date + timedelta(days=1) - timedelta(seconds=1)).isoformat()
    return since, until


def _data_confidence(session_count: int) -> Literal["HIGH", "LOW"]:
    """
    Return data confidence level based on session count.

    Returns ``"LOW"`` if fewer than the configured threshold sessions
    contributed to the window; ``"HIGH"`` otherwise.

    Args:
        session_count: Total sessions in the window.

    Returns:
        ``"HIGH"`` or ``"LOW"``.
    """
    threshold = settings.DASHBOARD_LOW_CONFIDENCE_SESSION_THRESHOLD
    return "HIGH" if session_count >= threshold else "LOW"


# ---------------------------------------------------------------------------#
# Metrics
# ---------------------------------------------------------------------------#

async def get_metrics(
    conn: aiosqlite.Connection,
    store_id: str,
    window: WindowMode = "today",
    date_str: Optional[str] = None,
    trace_id: str = "",
) -> MetricsResponse:
    """
    Compute current-window store KPIs and return a MetricsResponse.

    All metric computations exclude staff (is_staff=False enforced in
    the query layer).  Zero-visitor stores return all-zero metrics —
    never null, never 503.

    Args:
        conn:     Open aiosqlite connection.
        store_id: Store to compute metrics for.
        window:   Time window mode (today / last_hour / last_30min).
        date_str: ISO date override for ``"today"`` mode (YYYY-MM-DD).
        trace_id: Request trace ID for the response.

    Returns:
        Populated ``MetricsResponse`` Pydantic model.
    """
    since, until = _window_bounds(window, date_str)
    computed_at = datetime.now(timezone.utc).isoformat()
    date_out = date_str or datetime.now(timezone.utc).strftime("%Y-%m-%d")

    # Run independent queries concurrently via separate awaits
    unique_visitors = await metrics_q.get_unique_visitor_count(
        conn, store_id, since, until
    )
    active_visitors = await sessions_q.get_active_visitor_count(conn, store_id)
    conv_stats = await metrics_q.get_conversion_stats(conn, store_id, since, until)
    avg_dwell = await metrics_q.get_avg_dwell_overall(conn, store_id, since, until)
    queue_depth = await metrics_q.get_current_queue_depth(
        conn, store_id, since  # queue uses rolling window from `since`
    )
    abandon_stats = await metrics_q.get_abandonment_stats(
        conn, store_id, since, until
    )
    dwell_rows = await metrics_q.get_dwell_by_zone(conn, store_id, since, until)
    session_count = await metrics_q.get_session_count_for_window(
        conn, store_id, since, until
    )

    dwell_by_zone = [
        ZoneDwellMetric(
            zone_id=row["zone_id"],
            zone_name=row["zone_name"],
            zone_type=row["zone_type"],
            avg_dwell_seconds=float(row["avg_dwell_seconds"]),
            visit_count=int(row["visit_count"]),
        )
        for row in dwell_rows
    ]

    return MetricsResponse(
        store_id=store_id,
        date=date_out,
        window=window,
        computed_at=computed_at,
        unique_visitors=unique_visitors,
        active_visitors=active_visitors,
        conversion_rate=conv_stats["conversion_rate"],
        converted_count=conv_stats["converted_count"],
        avg_dwell_seconds=avg_dwell,
        queue_depth=queue_depth,
        abandonment_rate=abandon_stats["abandonment_rate"],
        dwell_by_zone=dwell_by_zone,
        data_confidence=_data_confidence(session_count),
        trace_id=trace_id,
    )


# ---------------------------------------------------------------------------#
# Funnel
# ---------------------------------------------------------------------------#

async def get_funnel(
    conn: aiosqlite.Connection,
    store_id: str,
    date_str: Optional[str] = None,
    trace_id: str = "",
) -> FunnelResponse:
    """
    Compute the conversion funnel for a store on a given date.

    All four stages are fetched in a single DB round-trip.
    Drop-off percentages are computed in Python from the counts.
    Counts are clamped to be monotonically non-increasing (data anomaly guard).

    Args:
        conn:     Open aiosqlite connection.
        store_id: Store to compute the funnel for.
        date_str: ISO date (YYYY-MM-DD). Defaults to today UTC.
        trace_id: Request trace ID for the response.

    Returns:
        Populated ``FunnelResponse`` Pydantic model.
    """
    since, until = _window_bounds("today", date_str)
    computed_at = datetime.now(timezone.utc).isoformat()
    date_out = date_str or datetime.now(timezone.utc).strftime("%Y-%m-%d")

    raw = await funnel_q.get_all_funnel_counts(conn, store_id, since, until)

    # Clamp to monotonically non-increasing (guard against data anomalies)
    entry = raw["entry"]
    zone_visit = min(raw["zone_visit"], entry)
    billing = min(raw["billing"], zone_visit)
    purchase = min(raw["purchase"], billing)

    if raw["zone_visit"] > entry or raw["billing"] > zone_visit or raw["purchase"] > billing:
        logger.warning(
            "Funnel counts clamped for store %s (raw=%s)", store_id, raw
        )

    def _pct(numerator: int, denominator: int) -> float:
        return round(numerator / denominator * 100.0, 1) if denominator > 0 else 0.0

    def _drop(prev: int, curr: int, base: int) -> float:
        return round((prev - curr) / base * 100.0, 1) if base > 0 else 0.0

    stages = [
        FunnelStage(
            stage="ENTRY",
            stage_label="Entered Store",
            count=entry,
            pct_of_entry=100.0 if entry > 0 else 0.0,
            drop_off_pct=0.0,
        ),
        FunnelStage(
            stage="ZONE_VISIT",
            stage_label="Visited Floor Zone",
            count=zone_visit,
            pct_of_entry=_pct(zone_visit, entry),
            drop_off_pct=_drop(entry, zone_visit, entry),
        ),
        FunnelStage(
            stage="BILLING_QUEUE",
            stage_label="Joined Billing Queue",
            count=billing,
            pct_of_entry=_pct(billing, entry),
            drop_off_pct=_drop(zone_visit, billing, entry),
        ),
        FunnelStage(
            stage="PURCHASE",
            stage_label="Completed Purchase",
            count=purchase,
            pct_of_entry=_pct(purchase, entry),
            drop_off_pct=_drop(billing, purchase, entry),
        ),
    ]

    summary = FunnelSummary(
        entry_to_zone_loss=_drop(entry, zone_visit, entry),
        zone_to_billing_loss=_drop(zone_visit, billing, entry),
        billing_to_purchase_loss=_drop(billing, purchase, entry),
    )

    return FunnelResponse(
        store_id=store_id,
        date=date_out,
        computed_at=computed_at,
        funnel=stages,
        summary=summary,
        session_count=entry,
        trace_id=trace_id,
    )


# ---------------------------------------------------------------------------#
# Heatmap
# ---------------------------------------------------------------------------#

async def get_heatmap(
    conn: aiosqlite.Connection,
    store_id: str,
    window: WindowMode = "today",
    date_str: Optional[str] = None,
    trace_id: str = "",
) -> HeatmapResponse:
    """
    Compute zone heatmap scores normalised 0–100 for a store.

    Normalisation basis is the maximum visit_count and avg_dwell across
    all zones in the response.  A store with a single zone scores 100.
    Dead zones (zero visits) score 0 on all dimensions.

    Args:
        conn:     Open aiosqlite connection.
        store_id: Store to compute the heatmap for.
        window:   Time window mode.
        date_str: ISO date override for ``"today"`` mode.
        trace_id: Request trace ID for the response.

    Returns:
        Populated ``HeatmapResponse`` Pydantic model.
    """
    since, until = _window_bounds(window, date_str)
    computed_at = datetime.now(timezone.utc).isoformat()
    date_out = date_str or datetime.now(timezone.utc).strftime("%Y-%m-%d")

    rows = await heatmap_q.get_zone_visit_stats(conn, store_id, since, until)
    session_count = await metrics_q.get_session_count_for_window(
        conn, store_id, since, until
    )

    if not rows:
        return HeatmapResponse(
            store_id=store_id,
            date=date_out,
            window=window,
            computed_at=computed_at,
            zones=[],
            data_confidence="LOW",
            normalisation_basis=NormalisationBasis(
                max_visit_count=0, max_avg_dwell_seconds=0.0
            ),
            trace_id=trace_id,
        )

    max_visits = max(int(r["visit_count"]) for r in rows)
    max_dwell = max(float(r["avg_dwell_seconds"]) for r in rows)

    zones: list[ZoneScore] = []
    for row in rows:
        vc = int(row["visit_count"])
        ds = float(row["avg_dwell_seconds"])

        visit_score = round(vc / max_visits * 100) if max_visits > 0 else 0
        dwell_score = round(ds / max_dwell * 100) if max_dwell > 0 else 0
        combined = (visit_score + dwell_score) // 2

        zones.append(
            ZoneScore(
                zone_id=row["zone_id"],
                zone_name=row["zone_name"],
                zone_type=row["zone_type"],
                visit_count=vc,
                avg_dwell_seconds=ds,
                visit_score=visit_score,
                dwell_score=dwell_score,
                combined_score=combined,
                is_dead_zone=(vc == 0),
            )
        )

    return HeatmapResponse(
        store_id=store_id,
        date=date_out,
        window=window,
        computed_at=computed_at,
        zones=zones,
        data_confidence=_data_confidence(session_count),
        normalisation_basis=NormalisationBasis(
            max_visit_count=max_visits,
            max_avg_dwell_seconds=max_dwell,
        ),
        trace_id=trace_id,
    )
