"""Databases for the integration tests, and a way to force two transactions to overlap."""

import asyncio
from collections.abc import Coroutine, Iterator
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

from alembic import command
from alembic.config import Config
from sqlalchemy import URL, Executable, NullPool, text
from sqlalchemy.ext.asyncio import create_async_engine

from core import database
from core.config import settings

MIGRATIONS = Path(__file__).parents[2] / "migrations"
OVERLAP_TIMEOUT_SECONDS = 10


def alembic_config() -> Config:
    """Without alembic.ini: its logging section would switch off the loggers of the app."""
    config = Config()
    config.set_main_option("script_location", str(MIGRATIONS).replace("%", "%%"))
    return config


@contextmanager
def app_uses(url: URL) -> Iterator[None]:
    """Points the settings (read by the migrations) and ``SessionLocal`` to this database."""
    old_url = settings.database_url
    settings.database_url = url.render_as_string(hide_password=False)
    # NullPool: every asyncio.run() is a new event loop and cannot reuse a connection.
    database.SessionLocal.configure(bind=create_async_engine(url, poolclass=NullPool))
    try:
        yield
    finally:
        settings.database_url = old_url
        database.SessionLocal.configure(bind=database.engine)


def create_template(server: URL) -> URL:
    """Creates an empty database and applies every migration. Not for async callers:
    ``migrations/env.py`` calls ``asyncio.run``.
    """
    template = server.set(database="template_migrated")
    _execute(server, f'CREATE DATABASE "{template.database}"')
    with app_uses(template):
        command.upgrade(alembic_config(), "head")
    return template


@contextmanager
def cloned_database(template: URL) -> Iterator[URL]:
    """A copy of the template, used by the app until the block ends."""
    server = template.set(database="postgres")
    clone = template.set(database=f"test_{uuid4().hex}")
    _execute(server, f'CREATE DATABASE "{clone.database}" TEMPLATE "{template.database}"')
    try:
        with app_uses(clone):
            yield clone
    finally:
        _execute(server, f'DROP DATABASE "{clone.database}" WITH (FORCE)')


def _execute(server: URL, statement: str) -> None:
    async def run():
        # AUTOCOMMIT: CREATE and DROP DATABASE do not work inside a transaction.
        engine = create_async_engine(server, poolclass=NullPool, isolation_level="AUTOCOMMIT")
        async with engine.connect() as connection:
            await connection.execute(text(statement))

    asyncio.run(run())


async def run_overlapping(lock: Executable, *calls: Coroutine) -> list:
    """Runs the calls so that they really meet in the database, and returns their results.

    ``lock`` is a statement that takes a lock every call needs. The calls start while it is
    held, and it is released only when PostgreSQL reports that all of them wait for a lock.
    An error of a call is returned, not raised.
    """
    async with asyncio.timeout(OVERLAP_TIMEOUT_SECONDS):
        async with database.SessionLocal() as holder:
            await holder.execute(lock)
            tasks = [asyncio.create_task(call) for call in calls]
            try:
                await _wait_until_all_blocked(tasks)
            except BaseException:
                for task in tasks:
                    task.cancel()
                raise
        # The holder's transaction has ended here, so the calls continue.
        return await asyncio.gather(*tasks, return_exceptions=True)


async def _wait_until_all_blocked(tasks: list[asyncio.Task]) -> None:
    blocked = text(
        "SELECT count(*) FROM pg_stat_activity "
        "WHERE datname = current_database() AND wait_event_type = 'Lock'"
    )
    while True:
        for task in tasks:
            assert not task.done(), f"A call finished without waiting for the lock: {task}"
        # A new session every time: a transaction sees pg_stat_activity as of its first read.
        async with database.SessionLocal() as db:
            if await db.scalar(blocked) == len(tasks):
                return
        await asyncio.sleep(0.02)
