# Settings are read at import time, so dummy values must be set before any app import.
# They replace real values: a test run must never use the addresses of a developer machine.
import os
from pathlib import Path

import pytest

# Active for the whole run: no test can connect to a database it did not start.
import tests.shared.database_guard  # noqa: F401

_DUMMY_ENV = {
    "ZITADEL_ISSUER": "http://zitadel.test",
    "ZITADEL_JWKS_URL": "http://zitadel.test/oauth/v2/keys",
    "ZITADEL_CLIENT_ID": "test-client-id",
    "ZITADEL_PROJECT_ID": "test-project-id",
    "DATABASE_URL": "postgresql+asyncpg://test:test@database.test:5432/test",
    "SEARXNG_URL": "http://searxng.test:8080",
    "CRAWL4AI_URL": "http://crawl4ai.test:11235",
    "CRAWL4AI_API_TOKEN": "test-token",
    "RABBITMQ_URL": "amqp://test:test@rabbitmq.test:5672/",
    "REDIS_URL": "redis://redis.test:6379/0",
    "LITELLM_PROXY_URL": "http://litellm.test:4000",
    "LITELLM_API_KEY": "sk-test",
    "LITELLM_MODEL": "test-model",
}

os.environ.update(_DUMMY_ENV)

TESTS_DIR = Path(__file__).parent
GROUPS = {"unit", "architecture", "integration"}


def pytest_collection_modifyitems(items):
    """Marks every test with the name of its group folder."""
    for item in items:
        group = item.path.relative_to(TESTS_DIR).parts[0]
        if group not in GROUPS:
            raise pytest.UsageError(f"{item.nodeid} must be in one of: {', '.join(sorted(GROUPS))}")
        item.add_marker(group)
