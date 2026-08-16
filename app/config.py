from functools import lru_cache
from typing import Literal

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import make_url


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "Response Time Monitoring Service"
    environment: str = "development"
    database_url: str = "postgresql+asyncpg://app:app@localhost:5432/response_monitoring"
    warning_threshold_seconds: int = Field(default=60, gt=0)
    overdue_threshold_seconds: int = Field(default=180, gt=0)
    sla_scan_interval_seconds: float = Field(default=2.0, gt=0)
    outbox_poll_interval_seconds: float = Field(default=0.5, gt=0)
    outbox_retry_base_seconds: float = Field(default=1.0, gt=0)
    outbox_max_attempts: int = Field(default=5, gt=0)
    outbox_lock_timeout_seconds: int = Field(default=60, gt=0)
    worker_batch_size: int = Field(default=100, gt=0, le=1000)
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"

    @field_validator("log_level", mode="before")
    @classmethod
    def normalize_log_level(cls, value: str) -> str:
        return value.upper()

    @field_validator("database_url")
    @classmethod
    def validate_database_url(cls, value: str) -> str:
        try:
            driver = make_url(value).drivername
        except Exception as exc:
            raise ValueError("DATABASE_URL must be a valid SQLAlchemy URL") from exc
        if driver != "postgresql+asyncpg":
            raise ValueError("DATABASE_URL must use the postgresql+asyncpg driver")
        return value

    @model_validator(mode="after")
    def validate_thresholds(self) -> "Settings":
        if self.overdue_threshold_seconds <= self.warning_threshold_seconds:
            raise ValueError("OVERDUE_THRESHOLD_SECONDS must exceed WARNING_THRESHOLD_SECONDS")
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
