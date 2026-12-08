# Settings are read at import time, so dummy values must be set before any app import.
import os

_DUMMY_ENV = {
    "ZITADEL_ISSUER": "http://zitadel.test",
    "ZITADEL_JWKS_URL": "http://zitadel.test/oauth/v2/keys",
    "ZITADEL_CLIENT_ID": "test-client-id",
    "ZITADEL_PROJECT_ID": "test-project-id",
    "DATABASE_URL": "postgresql+asyncpg://test:test@localhost:5432/test",
    "LITELLM_PROXY_URL": "http://litellm.test:4000",
    "LITELLM_API_KEY": "sk-test",
    "LITELLM_MODEL": "test-model",
}

for _key, _value in _DUMMY_ENV.items():
    os.environ.setdefault(_key, _value)
