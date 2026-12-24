from fastapi.testclient import TestClient

from core import config
from core.config import Settings, settings
from main import app


def test_auth_config_is_public_and_has_what_a_login_needs():
    response = TestClient(app).get("/auth/config")

    assert response.status_code == 200
    body = response.json()
    assert body["issuer"] == settings.ZITADEL_ISSUER
    assert body["client_id"] == settings.ZITADEL_CLIENT_ID
    assert f"project:id:{settings.ZITADEL_PROJECT_ID}:aud" in body["scope"]


def test_seed_file_wins_over_stale_environment_values(tmp_path, monkeypatch):
    seed_file = tmp_path / "seed.env"
    seed_file.write_text("ZITADEL_PROJECT_ID=from-seed\nZITADEL_CLIENT_ID=from-seed\n")
    monkeypatch.setattr(config, "ZITADEL_SEED_FILE", seed_file)
    monkeypatch.setenv("ZITADEL_PROJECT_ID", "stale")

    assert Settings().ZITADEL_PROJECT_ID == "from-seed"


def test_environment_is_used_without_a_seed_file(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ZITADEL_SEED_FILE", tmp_path / "missing.env")
    monkeypatch.setenv("ZITADEL_PROJECT_ID", "from-env")

    assert Settings().ZITADEL_PROJECT_ID == "from-env"
