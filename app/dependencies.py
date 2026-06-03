"""
FastAPI dependency injection functions.

Provides:
- ``get_db``            — yields the shared aiosqlite connection.
- ``get_store_or_404``  — validates store_id path param, raises 404 if unknown.
- ``get_known_stores``  — returns list of known store_id strings.
- ``get_zone_ids``      — returns set of floor zone_ids for a store.
- ``get_trace_id``      — returns a fresh UUID trace_id for the request.

All route handlers receive dependencies via FastAPI ``Depends()``.
No business logic lives here.
"""

from __future__ import annotations

import json
import logging
import uuid
from functools import lru_cache
from pathlib import Path
from typing import Any

import aiosqlite
from fastapi import Depends, HTTPException, Request

from app.config import settings
from app.database.connection import get_db

logger = logging.getLogger(__name__)


# --------------------------------------------------------------------------- #
# Store registry — loaded once from config/stores.json
# --------------------------------------------------------------------------- #

@lru_cache(maxsize=1)
def _load_stores_config() -> dict[str, Any]:
    """
    Load and cache the stores configuration from ``config/stores.json``.

    Returns:
        Parsed JSON dict with ``stores`` list.
    """
    path: Path = settings.STORES_CONFIG_PATH
    if not path.exists():
        logger.warning("stores.json not found at %s — no stores registered.", path)
        return {"stores": []}
    with open(path, encoding="utf-8") as f:
        return json.load(f)


@lru_cache(maxsize=1)
def _load_store_layout() -> dict[str, Any]:
    """
    Load and cache the store layout from ``sample_data/store_layout.json``.

    Returns:
        Parsed JSON dict with ``stores`` list containing zone definitions.
    """
    path: Path = settings.STORE_LAYOUT_PATH
    if not path.exists():
        logger.warning("store_layout.json not found at %s.", path)
        return {"stores": []}
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def get_known_store_ids() -> list[str]:
    """
    Return the list of all known store_id strings from stores.json.

    Returns:
        List of store_id strings (may be empty if config missing).
    """
    config = _load_stores_config()
    return [s["store_id"] for s in config.get("stores", [])]


def get_zone_ids_for_store(store_id: str) -> set[str]:
    """
    Return the set of non-entry zone_ids defined for a store.

    Excludes ENTRY zone types (they are not tracked in the dead-zone check).
    Returns an empty set if the store has no layout definition.

    Args:
        store_id: Store identifier.

    Returns:
        Set of zone_id strings.
    """
    layout = _load_store_layout()
    for store in layout.get("stores", []):
        if store.get("store_id") == store_id:
            return {
                z["zone_id"]
                for z in store.get("zones", [])
                if z.get("zone_type") != "ENTRY"
            }
    return set()


# --------------------------------------------------------------------------- #
# FastAPI Depends functions
# --------------------------------------------------------------------------- #

async def get_db_conn(
    conn: aiosqlite.Connection = Depends(get_db),
) -> aiosqlite.Connection:
    """
    Yield the shared aiosqlite connection.

    This is a thin wrapper around ``connection.get_db`` that makes the
    dependency name explicit in route signatures.

    Yields:
        Open aiosqlite connection.
    """
    yield conn


def validate_store_id(store_id: str) -> str:
    """
    Validate that ``store_id`` is a known store.

    Raises HTTP 404 with a structured body if the store is not registered
    in ``config/stores.json``.

    Args:
        store_id: Path parameter from the route.

    Returns:
        The validated store_id string.

    Raises:
        HTTPException: 404 if store_id is not recognised.
    """
    known = get_known_store_ids()
    if store_id not in known:
        raise HTTPException(
            status_code=404,
            detail={
                "error": "store_not_found",
                "detail": f"Store '{store_id}' is not registered in this system.",
                "known_stores": known,
            },
        )
    return store_id


def get_trace_id(request: Request) -> str:
    """
    Return the trace_id injected by the middleware for this request.

    Falls back to generating a new UUID if middleware was bypassed
    (e.g. in tests that call routes directly).

    Args:
        request: FastAPI Request object.

    Returns:
        UUID string trace_id.
    """
    return getattr(request.state, "trace_id", str(uuid.uuid4()))
