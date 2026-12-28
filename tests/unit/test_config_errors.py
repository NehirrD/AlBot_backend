import pytest
from pydantic import ValidationError

from core.config import LLMSettings, Settings


@pytest.mark.parametrize(
    ("settings", "secret", "missing"),
    [
        (Settings, "CRAWL4AI_API_TOKEN", "RABBITMQ_URL"),
        (LLMSettings, "LITELLM_API_KEY", "LITELLM_MODEL"),
    ],
)
def test_missing_variable_error_does_not_show_other_values(monkeypatch, settings, secret, missing):
    monkeypatch.setenv(secret, "very-secret-value")
    monkeypatch.delenv(missing)

    with pytest.raises(ValidationError) as error:
        settings(_env_file=None)

    assert missing in str(error.value)
    assert "secret-value" not in str(error.value)
