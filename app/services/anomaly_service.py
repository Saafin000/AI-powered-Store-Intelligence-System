"""
Anomaly service — stateless rule engine for store anomaly detection.

Responsibilities
----------------
- Run four anomaly checks on every GET /anomalies request:
  1. BILLING_QUEUE_SPIKE  — live queue depth exceeds threshold
  2. CONVERSION_DROP      — today's rate vs 7-day rolling average
  3. DEAD_ZONE            — any zone with no visits in 30 min
  4. STALE_FEED           — no events received in 10+ min
- Insert new anomaly rows when conditions are detected.
- Resolve existing anomaly rows when conditions have cleared.
- Assemble and return AnomalyResponse.

Stateless design: each call re-evaluates all conditions from the DB.
No in-memory state is kept between requests.

No SQL is written here.  All DB access goes through:
- app.database.queries.anomalies
- app.database.queries.metrics   (queue depth, conversion rate)
- app.database.queries.heatmap   (zone activity for dead-zone check)
- app.database.queries.health    (last event timestamp for stale feed)

Dependencies
------------
- app.database.queries.anomalies
- app.database.queries.metrics
- app.database.queries.heatmap
- app.database.queries.health
- app.models.anomalies  (AnomalyResponse, AnomalyItem)
- app.config            (thresholds)
"""

from __future__ import annotations

import json
import logging
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

import aiosqlite

from app.config import settings
from app.database.queries import anomalies as anomalies_q
from app.database.queries import heatmap as heatmap_q
from app.database.queries import health as health_q
from app.database.queries import metrics as metrics_q
from app.models.anomalies import AnomalyItem, AnomalyResponse

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------#
# Threshold loader — overrides Settings defaults from thresholds.json
# ---------------------------------------------------------------------------#

_thresholds: dict = {}


def load_thresholds(path: Optional[Path] = None) -> None:
    """
    Load anomaly thresholds from ``config/thresholds.json`` into memory.

    Overrides the pydantic Settings defaults.  Called once at startup.
    Safe to call multiple times (idempotent).

    Args:
        path: Optional override path. Defaults to ``settings.THRESHOLDS_CONFIG_PATH``.
    """
    global _thresholds
    target = path or settings.THRESHOLDS_CONFIG_PATH
    if target.exists():
        with open(target, encoding="utf-8") as f:
            _thresholds = json.load(f)
        logger.info("Anomaly thresholds loaded from %s", target)
    else:
        _thresholds = {}
        logger.warning("thresholds.json not found at %s — using Settings defaults.", target)


def _t(section: str, key: str, default):
    """Return a threshold value from the loaded JSON, falling back to ``default``."""
    return _thresholds.get(section, {}).get(key, default)


# ---------------------------------------------------------------------------#
# Helpers
# ---------------------------------------------------------------------------#

def _now_iso() -> str:
    """Return current UTC time as ISO-8601 string."""
    return datetime.now(timezone.utc).isoformat()


def _since_iso(minutes: int) -> str:
    """Return ISO-8601 UTC string for ``now - minutes``."""
    return (datetime.now(timezone.utc) - timedelta(minutes=minutes)).isoformat()


def _row_to_item(row: aiosqlite.Row) -> AnomalyItem:
    """Convert an aiosqlite.Row from the anomalies table to AnomalyItem."""
    return AnomalyItem(
        anomaly_id=row["anomaly_id"],
        anomaly_type=row["anomaly_type"],
        severity=row["severity"],
        detected_at=row["detected_at"],
        resolved_at=row["resolved_at"],
        is_active=bool(row["is_active"]),
        zone_id=row["zone_id"],
        zone_name=row["zone_name"],
        metric_value=row["metric_value"],
        threshold_value=row["threshold_value"],
        description=row["description"],
        suggested_action=row["suggested_action"],
    )


async def _upsert_anomaly(
    conn: aiosqlite.Connection,
    store_id: str,
    anomaly_type: str,
    severity: str,
    description: str,
    suggested_action: str,
    metric_value: Optional[float] = None,
    threshold_value: Optional[float] = None,
    zone_id: Optional[str] = None,
    zone_name: Optional[str] = None,
) -> None:
    """
    Insert a new anomaly row if no active row of this type already exists.

    Skips insertion if an identical active anomaly is already recorded
    (dedup guard — avoids growing the table on every request).

    Args:
        conn:             Open aiosqlite connection.
        store_id:         Store this anomaly belongs to.
        anomaly_type:     One of the four anomaly type literals.
        severity:         INFO / WARN / CRITICAL.
        description:      Plain English description.
        suggested_action: Operator action string.
        metric_value:     Observed metric value that triggered detection.
        threshold_value:  Configured threshold that was breached.
        zone_id:          Zone scope (for DEAD_ZONE); None for store-level.
        zone_name:        Human-readable zone label.
    """
    existing = await anomalies_q.get_active_anomaly_by_type(
        conn, store_id, anomaly_type, zone_id
    )
    if existing:
        return  # already active, no duplicate insert

    await anomalies_q.insert_anomaly(
        conn,
        {
            "anomaly_id":       str(uuid.uuid4()),
            "store_id":         store_id,
            "anomaly_type":     anomaly_type,
            "severity":         severity,
            "detected_at":      _now_iso(),
            "is_active":        True,
            "zone_id":          zone_id,
            "zone_name":        zone_name,
            "metric_value":     metric_value,
            "threshold_value":  threshold_value,
            "description":      description,
            "suggested_action": suggested_action,
        },
    )
    await conn.commit()
    logger.info(
        "Anomaly detected: store=%s type=%s severity=%s",
        store_id, anomaly_type, severity,
    )


# ---------------------------------------------------------------------------#
# Four anomaly checks
# ---------------------------------------------------------------------------#

async def _check_queue_spike(
    conn: aiosqlite.Connection,
    store_id: str,
) -> None:
    """
    Check for BILLING_QUEUE_SPIKE.

    Reads live queue depth.  Inserts WARN at >5, CRITICAL at >10.
    Resolves existing anomaly if queue depth is now within threshold.

    Args:
        conn:     Open aiosqlite connection.
        store_id: Store to check.
    """
    warn_threshold = _t("queue_spike", "warn_threshold", settings.QUEUE_SPIKE_WARN_THRESHOLD)
    crit_threshold = _t("queue_spike", "critical_threshold", settings.QUEUE_SPIKE_CRITICAL_THRESHOLD)
    since = _since_iso(30)  # 30-min rolling window for queue

    depth = await metrics_q.get_current_queue_depth(conn, store_id, since)

    if depth > crit_threshold:
        await _upsert_anomaly(
            conn, store_id, "BILLING_QUEUE_SPIKE", "CRITICAL",
            description=f"Billing queue depth is {depth} (threshold: {crit_threshold}).",
            suggested_action=_t("queue_spike", "suggested_action_critical",
                                "Open additional billing counter immediately."),
            metric_value=float(depth),
            threshold_value=float(crit_threshold),
        )
    elif depth > warn_threshold:
        await _upsert_anomaly(
            conn, store_id, "BILLING_QUEUE_SPIKE", "WARN",
            description=f"Billing queue depth is {depth} (threshold: {warn_threshold}).",
            suggested_action=_t("queue_spike", "suggested_action_warn",
                                "Monitor billing queue — consider opening second counter."),
            metric_value=float(depth),
            threshold_value=float(warn_threshold),
        )
    else:
        # Condition cleared — resolve any existing active anomaly
        await anomalies_q.resolve_anomalies_by_type(
            conn, store_id, "BILLING_QUEUE_SPIKE", _now_iso()
        )
        await conn.commit()


async def _check_conversion_drop(
    conn: aiosqlite.Connection,
    store_id: str,
) -> None:
    """
    Check for CONVERSION_DROP.

    Compares today's conversion rate against the 7-day rolling average.
    Inserts WARN if today's rate < rolling_avg * drop_factor.
    Requires a minimum number of sessions to avoid false positives on
    low-traffic days.

    Args:
        conn:     Open aiosqlite connection.
        store_id: Store to check.
    """
    drop_factor = _t("conversion_drop", "drop_factor", settings.CONVERSION_DROP_PCT)
    min_sessions = _t("conversion_drop", "min_sessions_required", 10)
    rolling_days = _t("conversion_drop", "rolling_days", 7)

    now = datetime.now(timezone.utc)
    today_since = now.replace(hour=0, minute=0, second=0, microsecond=0).isoformat()
    rolling_since = (now - timedelta(days=rolling_days)).isoformat()
    yesterday = (now - timedelta(days=1)).isoformat()

    # Today's conversion
    today_conv = await metrics_q.get_conversion_stats(conn, store_id, today_since)
    if today_conv["total_sessions"] < min_sessions:
        return  # not enough data

    # 7-day rolling average (excluding today)
    rolling_avg = await anomalies_q.get_conversion_rolling_average(
        conn, store_id, rolling_since, yesterday
    )
    if rolling_avg is None:
        return  # no historical data

    today_rate = today_conv["conversion_rate"]
    threshold = round(rolling_avg * drop_factor, 2)

    if today_rate < threshold:
        await _upsert_anomaly(
            conn, store_id, "CONVERSION_DROP", "WARN",
            description=(
                f"Today's conversion rate {today_rate:.1f}% is below "
                f"{drop_factor * 100:.0f}% of the {rolling_days}-day avg "
                f"({rolling_avg:.1f}%)."
            ),
            suggested_action=_t(
                "conversion_drop", "suggested_action",
                "Review floor staff deployment and zone engagement."
            ),
            metric_value=today_rate,
            threshold_value=threshold,
        )
    else:
        await anomalies_q.resolve_anomalies_by_type(
            conn, store_id, "CONVERSION_DROP", _now_iso()
        )
        await conn.commit()


async def _check_dead_zones(
    conn: aiosqlite.Connection,
    store_id: str,
    all_zone_ids: set[str],
) -> None:
    """
    Check for DEAD_ZONE anomalies.

    Compares the set of all known zone_ids (from store_layout.json) against
    zones that have had recent activity.  Zones absent from recent activity
    for > ``DEAD_ZONE_MINUTES`` trigger an INFO anomaly.

    Args:
        conn:         Open aiosqlite connection.
        store_id:     Store to check.
        all_zone_ids: Set of all zone_ids defined in store_layout.json
                      for this store (excludes ENTRY zone type).
    """
    dead_minutes = _t("dead_zone", "no_visit_minutes", settings.DEAD_ZONE_MINUTES)
    since = _since_iso(dead_minutes)

    active_zones = await heatmap_q.get_zones_with_recent_activity(
        conn, store_id, since
    )
    dead_zones = all_zone_ids - active_zones

    # Resolve anomalies for zones that are now active again
    active_anomaly_zone_ids: set[str] = set()
    for zone_id in all_zone_ids:
        existing = await anomalies_q.get_active_anomaly_by_type(
            conn, store_id, "DEAD_ZONE", zone_id
        )
        if existing:
            active_anomaly_zone_ids.add(zone_id)

    for zone_id in active_anomaly_zone_ids - dead_zones:
        await anomalies_q.resolve_anomalies_by_type(
            conn, store_id, "DEAD_ZONE", _now_iso()
        )
        await conn.commit()

    # Insert anomalies for newly dead zones
    for zone_id in dead_zones:
        await _upsert_anomaly(
            conn, store_id, "DEAD_ZONE", "INFO",
            description=(
                f"Zone '{zone_id}' has had no visitor activity "
                f"in the last {dead_minutes} minutes."
            ),
            suggested_action=_t(
                "dead_zone", "suggested_action",
                "Check camera feed for zone. Consider changing display or product placement."
            ),
            metric_value=float(dead_minutes),
            threshold_value=float(dead_minutes),
            zone_id=zone_id,
            zone_name=zone_id,  # zone_name resolved by caller if available
        )


async def _check_stale_feed(
    conn: aiosqlite.Connection,
    store_id: str,
) -> None:
    """
    Check for STALE_FEED anomaly.

    Reads the last ingested event timestamp for the store.  Raises WARN
    if gap > warn_minutes, CRITICAL if gap > critical_minutes.

    Args:
        conn:     Open aiosqlite connection.
        store_id: Store to check.
    """
    warn_min = _t("stale_feed", "warn_minutes", settings.STALE_FEED_WARN_MINUTES)
    crit_min = _t("stale_feed", "critical_minutes", settings.STALE_FEED_CRITICAL_MINUTES)

    rows = await health_q.get_last_ingested_per_store(conn)
    last_ts_map = {r["store_id"]: r["last_ingested_at"] for r in rows}
    last_ts = last_ts_map.get(store_id)

    if last_ts is None:
        # No events ever — emit INFO
        await _upsert_anomaly(
            conn, store_id, "STALE_FEED", "INFO",
            description="No events have ever been received for this store.",
            suggested_action="Verify pipeline is running and camera feeds are connected.",
            metric_value=None,
            threshold_value=float(warn_min),
        )
        return

    try:
        last_dt = datetime.fromisoformat(last_ts.replace("Z", "+00:00"))
        gap_minutes = (datetime.now(timezone.utc) - last_dt).total_seconds() / 60.0
    except ValueError:
        return

    if gap_minutes > crit_min:
        await _upsert_anomaly(
            conn, store_id, "STALE_FEED", "CRITICAL",
            description=f"No events received for {gap_minutes:.1f} minutes.",
            suggested_action=_t(
                "stale_feed", "suggested_action_critical",
                "Escalate to on-call engineer. Pipeline may have crashed."
            ),
            metric_value=round(gap_minutes, 1),
            threshold_value=float(crit_min),
        )
    elif gap_minutes > warn_min:
        await _upsert_anomaly(
            conn, store_id, "STALE_FEED", "WARN",
            description=f"No events received for {gap_minutes:.1f} minutes.",
            suggested_action=_t(
                "stale_feed", "suggested_action_warn",
                "Check pipeline process status and camera connectivity."
            ),
            metric_value=round(gap_minutes, 1),
            threshold_value=float(warn_min),
        )
    else:
        await anomalies_q.resolve_anomalies_by_type(
            conn, store_id, "STALE_FEED", _now_iso()
        )
        await conn.commit()


# ---------------------------------------------------------------------------#
# Public entry point
# ---------------------------------------------------------------------------#

async def get_anomalies(
    conn: aiosqlite.Connection,
    store_id: str,
    include_resolved: bool = False,
    all_zone_ids: Optional[set[str]] = None,
    trace_id: str = "",
) -> AnomalyResponse:
    """
    Run all anomaly checks and return the current anomaly state.

    Checks are run in order: queue spike → conversion drop → dead zones →
    stale feed.  Each check reads current DB state, inserts new anomalies
    if conditions are met, and resolves existing anomalies if conditions
    have cleared.

    Args:
        conn:             Open aiosqlite connection.
        store_id:         Store to evaluate anomalies for.
        include_resolved: If True, append resolved anomalies from last 24h.
        all_zone_ids:     Set of zone_ids from store_layout.json (for dead-zone
                          check).  Pass empty set to skip dead-zone check.
        trace_id:         Request trace ID.

    Returns:
        Populated ``AnomalyResponse`` Pydantic model.
    """
    computed_at = _now_iso()

    # Run all four checks
    await _check_queue_spike(conn, store_id)
    await _check_conversion_drop(conn, store_id)

    if all_zone_ids:
        await _check_dead_zones(conn, store_id, all_zone_ids)

    await _check_stale_feed(conn, store_id)

    # Read current active anomalies
    active_rows = await anomalies_q.get_active_anomalies(conn, store_id)
    items: list[AnomalyItem] = [_row_to_item(r) for r in active_rows]
    active_count = len(items)

    # Optionally append resolved anomalies from last 24h
    if include_resolved:
        since_24h = _since_iso(24 * 60)
        resolved_rows = await anomalies_q.get_recent_resolved_anomalies(
            conn, store_id, since_24h
        )
        items.extend(_row_to_item(r) for r in resolved_rows)

    return AnomalyResponse(
        store_id=store_id,
        computed_at=computed_at,
        active_count=active_count,
        anomalies=items,
        trace_id=trace_id,
    )
