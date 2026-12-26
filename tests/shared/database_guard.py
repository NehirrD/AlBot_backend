"""Refuses every database connection of a test run, except to the run's own container.

``tests/conftest.py`` imports this module, so the guard is active in every test group. It
sits below the settings: an engine that was built with a wrong address, by the app, by a
migration or by a test, still cannot connect.
"""

from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import event
from sqlalchemy.engine import Engine

_allowed: set[tuple[str, int]] = set()


class ForbiddenDatabaseError(Exception):
    """A test tried to connect to a database that this test run did not start."""


# On the class: covers every engine of the process, also those created earlier.
@event.listens_for(Engine, "do_connect")
def _refuse_foreign_servers(dialect, connection_record, args, kwargs) -> None:
    host, port = kwargs.get("host"), kwargs.get("port")
    # A list of hosts, or an address hidden in ``args``, never matches.
    if args or not isinstance(host, str) or (host, port) not in _allowed:
        raise ForbiddenDatabaseError(
            f"Tests may only connect to their own container, not to {host}:{port}"
        )


@contextmanager
def allow_database_server(host: str, port: int) -> Iterator[None]:
    """Only ``containers.py`` calls this, with the address of a container it started."""
    _allowed.add((host, port))
    try:
        yield
    finally:
        _allowed.discard((host, port))
