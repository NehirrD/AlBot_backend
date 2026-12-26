"""Signed-in users and clients. The only place in the tests that knows how a login works.

When authentication changes, change this file and every test follows. Only the tests of
authentication itself (``tests/unit/auth``) may build tokens or skip this module.
"""

from collections.abc import Iterator
from contextlib import contextmanager

from fastapi.testclient import TestClient

from core.database import get_db
from features.agent.registration import get_agent_facade
from features.auth.dependencies import CurrentUser, get_current_user


def make_user(sub: str) -> CurrentUser:
    return CurrentUser(sub=sub, email=f"{sub}@example.com", roles={"user"})


USER = make_user("u1")
STRANGER = make_user("u2")


@contextmanager
def signed_in_client(user: CurrentUser = USER, *, facade=None, db=None) -> Iterator[TestClient]:
    """An HTTP client whose requests come from ``user``.

    ``facade`` and ``db`` replace the agent facade and the database session of the app.
    """
    from main import app

    app.dependency_overrides[get_current_user] = lambda: user
    if facade is not None:
        app.dependency_overrides[get_agent_facade] = lambda: facade
    if db is not None:
        app.dependency_overrides[get_db] = lambda: db
    try:
        # No `with TestClient(...)`: the lifespan (real RabbitMQ connect) must not run.
        yield TestClient(app)
    finally:
        app.dependency_overrides.clear()
