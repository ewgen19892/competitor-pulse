import pytest
from pydantic import ValidationError

from competitorpulse.config import Settings


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    # Values exported in the developer's shell must not leak into these tests.
    for name in Settings.model_fields:
        monkeypatch.delenv(name.upper(), raising=False)


def test_defaults_match_the_spec(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:p@db/cp")

    s = Settings()

    assert s.database_url == "postgresql+psycopg://u:p@db/cp"
    assert (
        s.source_base_url,
        s.poll_interval_seconds,
        s.source_max_rps,
        s.source_timeout_seconds,
    ) == ("http://listing-source:4002", 900, 5, 10)
    assert (s.poll_max_concurrency, s.poll_retry_base_seconds) == (50, 30)
    assert (s.llm_base_url, s.llm_api_key, s.llm_model) == (
        "http://mock-llm:4001/v1",
        "mock-key",
        "mock-llm",
    )
    assert (
        s.llm_timeout_seconds,
        s.llm_max_attempts,
        s.llm_daily_call_cap,
        s.llm_max_concurrency,
        s.summary_max_age_hours,
    ) == (15, 3, 2000, 4, 24)
    assert s.log_level == "INFO"


def test_database_url_is_required() -> None:
    with pytest.raises(ValidationError):
        Settings()


@pytest.mark.parametrize("name", ["POLL_INTERVAL_SECONDS", "SOURCE_MAX_RPS", "LLM_TIMEOUT_SECONDS"])
def test_rejects_zero(monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:p@db/cp")
    monkeypatch.setenv(name, "0")

    with pytest.raises(ValidationError):
        Settings()


def test_cap_of_zero_is_allowed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:p@db/cp")
    monkeypatch.setenv("LLM_DAILY_CALL_CAP", "0")

    assert Settings().llm_daily_call_cap == 0
