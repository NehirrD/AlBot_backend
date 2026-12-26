"""The protection of the development database (tests/shared/database_guard.py)."""

import asyncio
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import create_async_engine

from core import database
from features.agent.internal.repository import AgentRepository
from tests.shared.database_guard import ForbiddenDatabaseError, allow_database_server


async def connect(url: str) -> None:
    async with create_async_engine(url).connect():
        pass


@pytest.mark.parametrize(
    "url",
    [
        "postgresql+asyncpg://albot:x@localhost:5432/albot_db",
        "postgresql+asyncpg://albot:x@127.0.0.1:1/albot_db",
        "postgresql+asyncpg://albot:x@/albot_db?host=localhost:1&host=localhost:5432",
        "postgresql+asyncpg://albot:x@/albot_db",
    ],
)
def test_a_server_the_run_did_not_start_is_refused(url):
    with allow_database_server("localhost", 1), pytest.raises(ForbiddenDatabaseError):
        asyncio.run(connect(url))


def test_the_engine_and_sessions_of_the_app_are_refused():
    with pytest.raises(ForbiddenDatabaseError):
        asyncio.run(AgentRepository().get_run(uuid4()))

    async def use_engine():
        async with database.engine.connect():
            pass

    with pytest.raises(ForbiddenDatabaseError):
        asyncio.run(use_engine())


def test_an_allowed_server_gets_past_the_guard_until_the_block_ends():
    url = "postgresql+asyncpg://x:x@localhost:1/x"  # nothing listens on port 1

    with allow_database_server("localhost", 1), pytest.raises(OSError):
        asyncio.run(connect(url))
    with pytest.raises(ForbiddenDatabaseError):
        asyncio.run(connect(url))
