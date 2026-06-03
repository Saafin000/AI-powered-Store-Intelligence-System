"""
Database schema: CREATE TABLE and CREATE INDEX statements.

All four tables are created here in a single initialisation pass called
once during application startup.  Indexes are created in the same call
so the schema is always self-contained and consistent.

Table design rationale (from the approved database architecture):
- events          : append-only ledger of every pipeline event
- visitor_sessions: one row per visit session (re-entries = new row)
- transactions    : POS line items loaded from pos_transactions.csv
- anomalies       : active/resolved anomaly log

All timestamps are stored as TEXT in ISO-8601 UTC format.
Booleans are stored as INTEGER (0/1) — SQLite has no native BOOLEAN.
"""

from __future__ import annotations

import logging

import aiosqlite

logger = logging.getLogger(__name__)


# --------------------------------------------------------------------------- #
# DDL statements
# --------------------------------------------------------------------------- #

_CREATE_EVENTS_TABLE = """
CREATE TABLE IF NOT EXISTS events (
    -- Identity
    event_id            TEXT    NOT NULL,
    store_id            TEXT    NOT NULL,
    camera_id           TEXT    NOT NULL,
    visitor_id          TEXT    NOT NULL,

    -- Event classification
    event_type          TEXT    NOT NULL
                        CHECK(event_type IN (
                            'ENTRY', 'EXIT', 'REENTRY',
                            'ZONE_ENTER', 'ZONE_EXIT', 'ZONE_DWELL',
                            'BILLING_QUEUE_JOIN', 'BILLING_QUEUE_ABANDON'
                        )),

    -- Timing
    timestamp           TEXT    NOT NULL,   -- ISO-8601 UTC (clip time)
    ingested_at         TEXT    NOT NULL,   -- ISO-8601 UTC (server receipt time)

    -- Zone (NULL for ENTRY / EXIT / REENTRY)
    zone_id             TEXT,
    zone_name           TEXT,
    zone_type           TEXT
                        CHECK(zone_type IN ('SHELF','DISPLAY','BILLING','ENTRY') OR zone_type IS NULL),

    -- Metrics payload
    dwell_ms            INTEGER NOT NULL DEFAULT 0,
    queue_depth         INTEGER,            -- populated for BILLING_QUEUE_JOIN
    queue_position      INTEGER,            -- position in queue at join/abandon

    -- Classification flags
    is_staff            INTEGER NOT NULL DEFAULT 0
                        CHECK(is_staff IN (0, 1)),
    confidence          REAL    NOT NULL
                        CHECK(confidence >= 0.0 AND confidence <= 1.0),

    -- Visitor attributes (optional, from detection model)
    gender_pred         TEXT    CHECK(gender_pred IN ('M','F','UNKNOWN') OR gender_pred IS NULL),
    age_pred            INTEGER,
    age_bucket          TEXT,
    is_face_hidden      INTEGER NOT NULL DEFAULT 0
                        CHECK(is_face_hidden IN (0, 1)),

    -- Group tracking
    group_id            TEXT,
    group_size          INTEGER CHECK(group_size >= 2 OR group_size IS NULL),

    -- Session ordering
    session_seq         INTEGER NOT NULL DEFAULT 0,

    -- Zone metadata
    zone_hotspot_x      REAL,
    zone_hotspot_y      REAL,
    is_revenue_zone     INTEGER DEFAULT 0
                        CHECK(is_revenue_zone IN (0, 1)),
    sku_zone            TEXT,

    -- Billing specific
    queue_join_timestamp TEXT,              -- ISO-8601, for BILLING_QUEUE_ABANDON
    wait_seconds        INTEGER,

    -- Re-entry link
    prior_session_id    TEXT,              -- set on REENTRY events

    -- Quality flag
    is_late_arrival     INTEGER NOT NULL DEFAULT 0
                        CHECK(is_late_arrival IN (0, 1)),

    PRIMARY KEY (event_id)
);
"""

_CREATE_EVENTS_INDEXES = [
    # Primary query axis for all metric endpoints
    "CREATE INDEX IF NOT EXISTS idx_events_store_time "
    "ON events(store_id, timestamp);",

    # Session lookups, funnel dedup, re-entry detection
    "CREATE INDEX IF NOT EXISTS idx_events_visitor "
    "ON events(visitor_id);",

    # Anomaly queries filter by event_type
    "CREATE INDEX IF NOT EXISTS idx_events_store_type "
    "ON events(store_id, event_type);",

    # Heatmap and dead-zone queries filter by zone_id
    "CREATE INDEX IF NOT EXISTS idx_events_store_zone "
    "ON events(store_id, zone_id);",

    # Staff exclusion filter on every metrics query
    "CREATE INDEX IF NOT EXISTS idx_events_staff "
    "ON events(store_id, is_staff);",

    # Health endpoint: last ingested event per store
    "CREATE INDEX IF NOT EXISTS idx_events_ingested "
    "ON events(store_id, ingested_at);",
]


_CREATE_VISITOR_SESSIONS_TABLE = """
CREATE TABLE IF NOT EXISTS visitor_sessions (
    -- Identity
    session_id          TEXT    NOT NULL,
    visitor_id          TEXT    NOT NULL,
    store_id            TEXT    NOT NULL,

    -- Timing
    entry_time          TEXT    NOT NULL,   -- ISO-8601 UTC
    exit_time           TEXT,               -- NULL while visitor is in store
    duration_seconds    INTEGER,            -- computed on EXIT

    -- Re-entry tracking
    is_reentry          INTEGER NOT NULL DEFAULT 0
                        CHECK(is_reentry IN (0, 1)),
    reentry_count       INTEGER NOT NULL DEFAULT 0,  -- updated on child re-entry
    prior_session_id    TEXT,               -- FK to session_id of original visit

    -- Funnel stage flags (updated as events arrive)
    reached_zone        INTEGER NOT NULL DEFAULT 0
                        CHECK(reached_zone IN (0, 1)),
    reached_billing     INTEGER NOT NULL DEFAULT 0
                        CHECK(reached_billing IN (0, 1)),
    converted           INTEGER NOT NULL DEFAULT 0
                        CHECK(converted IN (0, 1)),
    conversion_time     TEXT,               -- timestamp of matched POS transaction
    basket_value_inr    REAL,               -- total basket from matched transaction

    -- Group tracking
    group_id            TEXT,
    group_size          INTEGER,

    -- Classification
    is_staff            INTEGER NOT NULL DEFAULT 0
                        CHECK(is_staff IN (0, 1)),

    -- Visitor attributes (carried from ENTRY event)
    gender_pred         TEXT,
    age_bucket          TEXT,

    -- Housekeeping
    created_at          TEXT    NOT NULL,   -- ISO-8601 UTC server time
    updated_at          TEXT    NOT NULL,   -- ISO-8601 UTC, updated per event

    PRIMARY KEY (session_id)
);
"""

_CREATE_VISITOR_SESSIONS_INDEXES = [
    # Funnel and metrics: time-windowed visitor counts
    "CREATE INDEX IF NOT EXISTS idx_sessions_store_entry "
    "ON visitor_sessions(store_id, entry_time);",

    # Conversion rate: SUM(converted)/COUNT(*) on this index
    "CREATE INDEX IF NOT EXISTS idx_sessions_store_converted "
    "ON visitor_sessions(store_id, converted);",

    # Re-entry queries
    "CREATE INDEX IF NOT EXISTS idx_sessions_store_reentry "
    "ON visitor_sessions(store_id, is_reentry);",

    # Session lookup by visitor (Re-ID, dedup)
    "CREATE INDEX IF NOT EXISTS idx_sessions_visitor "
    "ON visitor_sessions(visitor_id);",

    # Active session count (exit_time IS NULL)
    "CREATE INDEX IF NOT EXISTS idx_sessions_exit "
    "ON visitor_sessions(store_id, exit_time);",

    # Re-entry chain traversal
    "CREATE INDEX IF NOT EXISTS idx_sessions_prior "
    "ON visitor_sessions(prior_session_id);",
]


_CREATE_TRANSACTIONS_TABLE = """
CREATE TABLE IF NOT EXISTS transactions (
    -- Identity
    transaction_id      TEXT    NOT NULL,   -- store_id + date + time hash
    store_id            TEXT    NOT NULL,
    order_id            INTEGER NOT NULL,

    -- Timing (merged from order_date + order_time columns in CSV)
    transaction_ts      TEXT    NOT NULL,   -- ISO-8601 UTC

    -- Line item
    product_id          TEXT    NOT NULL,
    brand_name          TEXT,
    total_amount        REAL    NOT NULL DEFAULT 0.0,

    -- Basket grouping: multiple line items sharing same (store, date, time)
    basket_id           TEXT    NOT NULL,   -- store_id|order_date|order_time

    -- POS correlation result (set when a visitor session is matched)
    matched_session_id  TEXT,              -- FK to visitor_sessions.session_id

    -- Housekeeping
    created_at          TEXT    NOT NULL,

    PRIMARY KEY (transaction_id)
);
"""

_CREATE_TRANSACTIONS_INDEXES = [
    # POS correlation time-window lookup: store + time range
    "CREATE INDEX IF NOT EXISTS idx_txn_store_time "
    "ON transactions(store_id, transaction_ts);",

    # Basket grouping (aggregate total_amount per basket)
    "CREATE INDEX IF NOT EXISTS idx_txn_basket "
    "ON transactions(basket_id);",

    # Reverse lookup: which session matched this basket
    "CREATE INDEX IF NOT EXISTS idx_txn_matched "
    "ON transactions(matched_session_id);",
]


_CREATE_ANOMALIES_TABLE = """
CREATE TABLE IF NOT EXISTS anomalies (
    -- Identity
    anomaly_id          TEXT    NOT NULL,   -- UUID v4

    store_id            TEXT    NOT NULL,
    anomaly_type        TEXT    NOT NULL
                        CHECK(anomaly_type IN (
                            'BILLING_QUEUE_SPIKE',
                            'CONVERSION_DROP',
                            'DEAD_ZONE',
                            'STALE_FEED'
                        )),
    severity            TEXT    NOT NULL
                        CHECK(severity IN ('INFO','WARN','CRITICAL')),

    -- Lifecycle
    detected_at         TEXT    NOT NULL,   -- ISO-8601 UTC
    resolved_at         TEXT,               -- NULL while active
    is_active           INTEGER NOT NULL DEFAULT 1
                        CHECK(is_active IN (0, 1)),

    -- Context
    zone_id             TEXT,               -- NULL for store-level anomalies
    zone_name           TEXT,
    metric_value        REAL,               -- observed value e.g. queue_depth=8
    threshold_value     REAL,               -- trigger threshold e.g. 5

    -- Human-readable output
    description         TEXT    NOT NULL,
    suggested_action    TEXT    NOT NULL,

    PRIMARY KEY (anomaly_id)
);
"""

_CREATE_ANOMALIES_INDEXES = [
    # Primary query: active anomalies per store
    "CREATE INDEX IF NOT EXISTS idx_anomalies_store_active "
    "ON anomalies(store_id, is_active);",

    # Historical anomaly lookup with time filter
    "CREATE INDEX IF NOT EXISTS idx_anomalies_store_time "
    "ON anomalies(store_id, detected_at);",

    # Dedup check: is this anomaly type already active for this store?
    "CREATE INDEX IF NOT EXISTS idx_anomalies_type_active "
    "ON anomalies(store_id, anomaly_type, is_active);",
]


# --------------------------------------------------------------------------- #
# Public initialisation function
# --------------------------------------------------------------------------- #

async def init_schema(conn: aiosqlite.Connection) -> None:
    """
    Create all tables and indexes if they do not already exist.

    This function is idempotent — safe to call on every startup.
    Uses IF NOT EXISTS on all statements so existing data is never
    affected.

    Args:
        conn: An open aiosqlite connection (from connection.get_db_connection).
    """
    logger.info("Initialising database schema...")

    ddl_steps: list[tuple[str, list[str]]] = [
        ("events", [_CREATE_EVENTS_TABLE] + _CREATE_EVENTS_INDEXES),
        ("visitor_sessions", [_CREATE_VISITOR_SESSIONS_TABLE] + _CREATE_VISITOR_SESSIONS_INDEXES),
        ("transactions", [_CREATE_TRANSACTIONS_TABLE] + _CREATE_TRANSACTIONS_INDEXES),
        ("anomalies", [_CREATE_ANOMALIES_TABLE] + _CREATE_ANOMALIES_INDEXES),
    ]

    for table_name, statements in ddl_steps:
        for sql in statements:
            await conn.execute(sql)
        logger.debug("Schema ready for table: %s", table_name)

    await conn.commit()
    logger.info("Database schema initialisation complete.")


async def get_table_names(conn: aiosqlite.Connection) -> list[str]:
    """
    Return a list of all user-created table names in the database.

    Useful for health checks and schema validation in tests.

    Args:
        conn: An open aiosqlite connection.

    Returns:
        List of table name strings.
    """
    cursor = await conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%';"
    )
    rows = await cursor.fetchall()
    return [row[0] for row in rows]
