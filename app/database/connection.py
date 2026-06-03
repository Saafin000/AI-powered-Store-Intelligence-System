"""
SQLite async connection management using aiosqlite.

Design decisions:
- WAL (Write-Ahead Logging) mode is enabled on first connect so that
  concurrent reads do not block writes and vice-versa.  This matters
  when the WebSocket heartbeat loop reads while an ingest POST writes.
- A single module-level connection is held open for the lifetime of the
  FastAPI process (opened in lifespan, closed on shutdown).
- Query modules receive the live connection via FastAPI's Depends(),
  so they never open their own connections.
- Row factory is set to aiosqlite.Row so all query results support
  both integer indexing and column-name access (row["column_name"]).
- Foreign key enforcement is enabled per-connection.
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from typing import AsyncGenerator

import aiosqlite

from app.config import settings

logger = logging.getLogger(__name__)

# Module-level reference to the single shared connection.
# Set by `open_db()`, cleared by `close_db()`.
_db: aiosqlite.Connection | None = None


async def open_db() -> None:
    """
    Open the SQLite database connection and configure it for production use.

    Must be called once during application startup (FastAPI lifespan).
    Enables WAL mode, sets the row factory, and enforces foreign keys.

    Raises:
        RuntimeError: If the connection is already open.
    """
    global _db

    if _db is not None:
        raise RuntimeError("Database connection is already open.")

    # Ensure the parent data/ directory exists before opening the file.
    settings.DATABASE_PATH.parent.mkdir(parents=True, exist_ok=True)

    logger.info("Opening SQLite database at %s", settings.DATABASE_PATH)

    _db = await aiosqlite.connect(
        database=str(settings.DATABASE_PATH),
        timeout=settings.DB_TIMEOUT_SECONDS,
    )

    # Return rows as aiosqlite.Row objects (dict-like access by column name).
    _db.row_factory = aiosqlite.Row

    # WAL mode: readers do not block writers, writers do not block readers.
    if settings.DB_WAL_MODE:
        await _db.execute("PRAGMA journal_mode=WAL;")
        logger.debug("WAL mode enabled.")

    # Enforce referential integrity at the SQLite level.
    await _db.execute("PRAGMA foreign_keys=ON;")

    # Reasonable cache size: 64 MB (negative value = kibibytes).
    await _db.execute("PRAGMA cache_size=-65536;")

    # Synchronous=NORMAL is safe with WAL and offers better write throughput
    # than the default FULL mode.
    await _db.execute("PRAGMA synchronous=NORMAL;")

    await _db.commit()
    logger.info("Database connection ready.")


async def close_db() -> None:
    """
    Close the SQLite database connection gracefully.

    Must be called once during application shutdown (FastAPI lifespan).
    Safe to call even if the connection was never opened.
    """
    global _db

    if _db is None:
        logger.warning("close_db() called but no connection is open.")
        return

    await _db.close()
    _db = None
    logger.info("Database connection closed.")


def get_db_connection() -> aiosqlite.Connection:
    """
    Return the live database connection.

    Raises:
        RuntimeError: If called before open_db() or after close_db().
    """
    if _db is None:
        raise RuntimeError(
            "Database is not connected. "
            "Ensure open_db() was called during application startup."
        )
    return _db


async def get_db() -> AsyncGenerator[aiosqlite.Connection, None]:
    """
    FastAPI dependency that yields the shared database connection.

    Usage in route handlers::

        @router.get("/example")
        async def example(conn: aiosqlite.Connection = Depends(get_db)):
            ...

    The connection is NOT closed after yield — it is shared and managed
    by the application lifespan, not per-request.
    """
    yield get_db_connection()


async def ping_db() -> tuple[bool, float]:
    """
    Execute a lightweight query to verify database connectivity.

    Returns:
        A tuple of (is_connected: bool, latency_ms: float).
        latency_ms is 0.0 if the connection is unavailable.
    """
    import time

    try:
        conn = get_db_connection()
        start = time.monotonic()
        await conn.execute("SELECT 1;")
        latency_ms = round((time.monotonic() - start) * 1000, 2)
        return True, latency_ms
    except Exception as exc:  # noqa: BLE001
        logger.error("Database ping failed: %s", exc)
        return False, 0.0


@asynccontextmanager
async def transaction(conn: aiosqlite.Connection) -> AsyncGenerator[None, None]:
    """
    Async context manager that wraps a block in an explicit SQLite transaction.

    Commits on clean exit, rolls back on any exception.

    Usage::

        async with transaction(conn):
            await conn.execute("INSERT ...")
            await conn.execute("UPDATE ...")
        # committed here

    Args:
        conn: The aiosqlite connection to use for the transaction.
    """
    try:
        yield
        await conn.commit()
    except Exception:
        await conn.rollback()
        raise
