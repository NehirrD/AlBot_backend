import pytest
from fastapi.testclient import TestClient

from core.config import Settings, settings
from main import app


def test_auth_config_is_public_and_has_what_a_login_needs():
    response = TestClient(app).get("/auth/config")

    assert response.status_code == 200
    body = response.json()
    assert body["issuer"] == settings.ZITADEL_ISSUER
    assert body["client_id"] == settings.ZITADEL_CLIENT_ID
    assert f"project:id:{settings.ZITADEL_PROJECT_ID}:aud" in body["scope"]


@pytest.fixture
def env_files(tmp_path, monkeypatch):
    """A `.env` with an old ID and a seed file with the current one, as on a developer machine."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text("ZITADEL_PROJECT_ID=stale\n")
    (tmp_path / ".zitadel").mkdir()
    (tmp_path / ".zitadel" / "seed.env").write_text("ZITADEL_PROJECT_ID=from-seed\n")


def test_seed_file_wins_over_a_stale_dotenv_file(env_files, monkeypatch):
    monkeypatch.delenv("ZITADEL_PROJECT_ID")

    assert Settings().ZITADEL_PROJECT_ID == "from-seed"


def test_real_environment_variable_wins_over_every_file(env_files, monkeypatch):
    monkeypatch.setenv("ZITADEL_PROJECT_ID", "from-environment")

    assert Settings().ZITADEL_PROJECT_ID == "from-environment"
