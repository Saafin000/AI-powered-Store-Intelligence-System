"""
FastAPI application factory and lifespan.

Responsibilities
----------------
- Create the FastAPI app instance.
- Register the TraceID middleware.
- Register all API routers.
- Run startup tasks in the lifespan context:
    1. Open the SQLite database connection.
    2. Initialise the schema (idempotent).
    3. Load POS data into memory.
    4. Load anomaly thresholds.
- Run shutdown tasks: close the DB connection.

Import this module's ``app`` object in docker-compose / uvicorn:
    uvicorn app.main:app --host 0.0.0.0 --port 8000
"""

from __future__ import annotations

import logging
import logging.config
from contextlib import asynccontextmanager
from typing import AsyncGenerator

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.config import settings
from app.database.connection import close_db, open_db, get_db_connection
from app.database.schema import init_schema
from app.middleware import TraceIDMiddleware
from app.services.event_ingestion_service import load_pos_data
from app.services.anomaly_service import load_thresholds

# Routers
from app.api.routers.ingest import router as ingest_router
from app.api.routers.metrics import router as metrics_router
from app.api.routers.funnel import router as funnel_router
from app.api.routers.heatmap import router as heatmap_router
from app.api.routers.anomalies import router as anomalies_router
from app.api.routers.health import router as health_router

logger = logging.getLogger(__name__)


# --------------------------------------------------------------------------- #
# Logging configuration
# --------------------------------------------------------------------------- #

def _configure_logging() -> None:
    """Configure structured JSON-friendly logging for the application."""
    logging.config.dictConfig(
        {
            "version": 1,
            "disable_existing_loggers": False,
            "formatters": {
                "json": {
                    "format": "%(message)s",
                },
                "standard": {
                    "format": "%(asctime)s [%(levelname)s] %(name)s: %(message)s",
                },
            },
            "handlers": {
                "console": {
                    "class": "logging.StreamHandler",
                    "formatter": "standard",
                    "stream": "ext://sys.stdout",
                },
            },
            "root": {
                "level": settings.LOG_LEVEL,
                "handlers": ["console"],
            },
            "loggers": {
                "store_intelligence.access": {
                    "level": "INFO",
                    "handlers": ["console"],
                    "propagate": False,
                },
            },
        }
    )


# --------------------------------------------------------------------------- #
# Lifespan
# --------------------------------------------------------------------------- #

@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    """
    Application lifespan context manager.

    Startup sequence (in order):
    1. Configure logging.
    2. Open SQLite connection with WAL mode.
    3. Initialise DB schema (CREATE TABLE IF NOT EXISTS).
    4. Load POS data into memory for correlation.
    5. Load anomaly thresholds from config/thresholds.json.

    Shutdown sequence:
    1. Close SQLite connection gracefully.
    """
    _configure_logging()
    logger.info("Starting %s v%s", settings.APP_NAME, settings.APP_VERSION)

    # 1. Open DB
    await open_db()

    # 2. Initialise schema
    conn = get_db_connection()
    await init_schema(conn)

    # 3. Load POS data
    pos_count = load_pos_data()
    logger.info("POS correlation ready: %d baskets loaded.", pos_count)

    # 4. Load anomaly thresholds
    load_thresholds()

    logger.info("%s startup complete.", settings.APP_NAME)

    yield  # Application runs here

    # Shutdown
    logger.info("Shutting down %s...", settings.APP_NAME)
    await close_db()
    logger.info("Shutdown complete.")


# --------------------------------------------------------------------------- #
# App factory
# --------------------------------------------------------------------------- #

def create_app() -> FastAPI:
    """
    Create and configure the FastAPI application.

    Returns:
        Configured FastAPI instance.
    """
    app = FastAPI(
        title=settings.APP_NAME,
        version=settings.APP_VERSION,
        description="""
## Store Intelligence API

End-to-end retail analytics API built on raw CCTV footage.

### Pipeline
Raw CCTV → YOLOv8 Detection → ByteTrack → Event Stream → This API

### Endpoints
- **POST /events/ingest** — receive structured events from the pipeline
- **GET /stores/{id}/metrics** — real-time KPIs
- **GET /stores/{id}/funnel** — conversion funnel by stage
- **GET /stores/{id}/heatmap** — zone engagement heatmap (0–100 scores)
- **GET /stores/{id}/anomalies** — active operational anomalies
- **GET /health** — system health and feed freshness
        """,
        docs_url="/docs",
        redoc_url="/redoc",
        openapi_url="/openapi.json",
        lifespan=lifespan,
    )

    # Middleware (registered before routers so it wraps all requests)
    app.add_middleware(TraceIDMiddleware)

    # Routers
    app.include_router(ingest_router)
    app.include_router(metrics_router)
    app.include_router(funnel_router)
    app.include_router(heatmap_router)
    app.include_router(anomalies_router)
    app.include_router(health_router)

    # Global exception handler — no raw stack traces in responses
    @app.exception_handler(Exception)
    async def global_exception_handler(request: Request, exc: Exception) -> JSONResponse:
        """Catch-all handler that returns structured JSON, never a raw traceback."""
        logger.error("Unhandled exception: %s", exc, exc_info=True)
        trace_id = getattr(request.state, "trace_id", "unknown")
        return JSONResponse(
            status_code=503,
            content={
                "error": "internal_error",
                "detail": "An unexpected error occurred. Please retry.",
                "trace_id": trace_id,
            },
        )

    return app


# Module-level app instance — used by uvicorn
app: FastAPI = create_app()
