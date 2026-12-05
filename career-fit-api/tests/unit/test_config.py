"""Unit tests for app.config.Settings and get_settings()."""

import pytest
from pydantic import ValidationError

from app.config import Settings, get_settings


def test_settings_defaults() -> None:
    # Bypass the local .env file so we assert on the actual class defaults,
    # not whatever a developer's local environment happens to set.
    settings = Settings(_env_file=None)

    assert settings.APP_NAME == "Career Fit Intelligence API"
    assert settings.API_PREFIX == "/v1"
    assert settings.LLM_PROVIDER == "groq"
    assert settings.LLM_MODEL == "openai/gpt-oss-120b"  # older llama-3.x defaults are shut down
    assert settings.CV_MAX_CHARS == 50_000
    assert settings.LLM_MAX_TOKENS == 8000
    assert settings.LLM_TOTAL_TIMEOUT == 120.0
    assert settings.DEBUG is False
    assert settings.DEFAULT_ANALYSIS_LEVEL == "full"


def test_get_settings_returns_singleton() -> None:
    first = get_settings()
    second = get_settings()

    assert first is second


@pytest.mark.parametrize("value", [0, -5])
def test_cv_max_chars_must_be_positive(value: int) -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, CV_MAX_CHARS=value)
