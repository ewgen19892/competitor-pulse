"""Settings for both processes, read from the environment at start-up."""

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    # Compose passes everything through the environment; a stray .env must not change behaviour.
    model_config = SettingsConfigDict(env_file=None)

    database_url: str
    source_base_url: str = "http://listing-source:4002"
    poll_interval_seconds: float = Field(default=900, gt=0)
    source_max_rps: float = Field(default=5, gt=0)
    source_timeout_seconds: float = Field(default=10, gt=0)
    poll_max_concurrency: int = Field(default=50, ge=1)
    poll_retry_base_seconds: float = Field(default=30, gt=0)
    llm_base_url: str = "http://mock-llm:4001/v1"
    llm_api_key: str = "mock-key"
    llm_model: str = "mock-llm"
    llm_timeout_seconds: float = Field(default=15, gt=0)
    llm_max_attempts: int = Field(default=3, ge=1)
    llm_daily_call_cap: int = Field(default=2000, ge=0)
    llm_max_concurrency: int = Field(default=4, ge=1)
    summary_max_age_hours: float = Field(default=24, gt=0)
    log_level: str = "INFO"
