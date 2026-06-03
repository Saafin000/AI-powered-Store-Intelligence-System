"""
Application configuration via pydantic-settings.

All settings are read from environment variables or .env file.
A single Settings singleton is exported as `settings` and imported
throughout the application.  No business logic lives here.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Central configuration for the Store Intelligence API."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # ------------------------------------------------------------------ #
    # Application
    # ------------------------------------------------------------------ #
    APP_NAME: str = "Store Intelligence API"
    APP_VERSION: str = "1.0.0"
    DEBUG: bool = False

    # ------------------------------------------------------------------ #
    # Server
    # ------------------------------------------------------------------ #
    API_HOST: str = "0.0.0.0"
    API_PORT: int = 8000
    LOG_LEVEL: str = "INFO"

    # ------------------------------------------------------------------ #
    # Paths  (resolved relative to project root at runtime)
    # ------------------------------------------------------------------ #
    BASE_DIR: Path = Path(__file__).resolve().parent.parent
    DATABASE_PATH: Path = BASE_DIR / "data" / "store_intelligence.db"
    STORE_LAYOUT_PATH: Path = BASE_DIR / "sample_data" / "store_layout.json"
    STORES_CONFIG_PATH: Path = BASE_DIR / "config" / "stores.json"
    THRESHOLDS_CONFIG_PATH: Path = BASE_DIR / "config" / "thresholds.json"
    POS_DATA_PATH: Path = BASE_DIR / "sample_data" / "pos_transactions.csv"
    EVENTS_OUTPUT_PATH: Path = BASE_DIR / "data" / "events_output.jsonl"

    # ------------------------------------------------------------------ #
    # Database
    # ------------------------------------------------------------------ #
    DB_WAL_MODE: bool = True
    DB_TIMEOUT_SECONDS: float = 30.0

    # ------------------------------------------------------------------ #
    # Ingest
    # ------------------------------------------------------------------ #
    INGEST_MAX_BATCH_SIZE: int = 500
    INGEST_MIN_CONFIDENCE: float = 0.25
    # Seconds a late-arriving event is still accepted (soft tolerance)
    INGEST_LATE_ARRIVAL_TOLERANCE_SECONDS: int = 30

    # ------------------------------------------------------------------ #
    # Anomaly thresholds  (overridden by config/thresholds.json at runtime)
    # ------------------------------------------------------------------ #
    QUEUE_SPIKE_WARN_THRESHOLD: int = 5
    QUEUE_SPIKE_CRITICAL_THRESHOLD: int = 10
    CONVERSION_DROP_PCT: float = 0.80      # today < 7d_avg * 0.80 → WARN
    DEAD_ZONE_MINUTES: int = 30
    STALE_FEED_WARN_MINUTES: int = 10
    STALE_FEED_CRITICAL_MINUTES: int = 30

    # ------------------------------------------------------------------ #
    # POS correlation
    # ------------------------------------------------------------------ #
    POS_CORRELATION_WINDOW_MINUTES: int = 5

    # ------------------------------------------------------------------ #
    # Re-ID
    # ------------------------------------------------------------------ #
    REID_SIMILARITY_THRESHOLD: float = 0.65
    REID_TRAJECTORY_BUFFER_FRAMES: int = 30

    # ------------------------------------------------------------------ #
    # WebSocket
    # ------------------------------------------------------------------ #
    WS_HEARTBEAT_SECONDS: int = 30

    # ------------------------------------------------------------------ #
    # Dashboard
    # ------------------------------------------------------------------ #
    DASHBOARD_POLL_SECONDS: int = 3
    DASHBOARD_LOW_CONFIDENCE_SESSION_THRESHOLD: int = 20

    # ------------------------------------------------------------------ #
    # Validators
    # ------------------------------------------------------------------ #
    @field_validator("LOG_LEVEL")
    @classmethod
    def validate_log_level(cls, v: str) -> str:
        """Ensure LOG_LEVEL is a valid Python logging level."""
        allowed = {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}
        upper = v.upper()
        if upper not in allowed:
            raise ValueError(f"LOG_LEVEL must be one of {allowed}, got '{v}'")
        return upper

    @field_validator("INGEST_MIN_CONFIDENCE")
    @classmethod
    def validate_min_confidence(cls, v: float) -> float:
        """Confidence threshold must be in (0, 1]."""
        if not (0.0 < v <= 1.0):
            raise ValueError(f"INGEST_MIN_CONFIDENCE must be in (0, 1], got {v}")
        return v

    @field_validator("REID_SIMILARITY_THRESHOLD")
    @classmethod
    def validate_reid_threshold(cls, v: float) -> float:
        """Re-ID threshold must be in (0, 1]."""
        if not (0.0 < v <= 1.0):
            raise ValueError(f"REID_SIMILARITY_THRESHOLD must be in (0, 1], got {v}")
        return v


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """
    Return the cached Settings singleton.

    Using lru_cache ensures the .env file is read only once per process
    lifetime, and the same object is shared across all imports.
    """
    return Settings()


# Module-level singleton — import this everywhere.
settings: Settings = get_settings()
