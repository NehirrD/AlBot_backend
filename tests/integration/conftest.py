"""One PostgreSQL per run, migrated once; every test module works on its own copy.

A test only needs to be in this folder: ``SessionLocal`` already points to the copy.
"""

import pytest

from tests.shared.containers import docker_problem, postgres_server
from tests.shared.database import cloned_database, create_template


@pytest.fixture(scope="session")
def template_database():
    if problem := docker_problem():
        pytest.skip(f"{problem}. Integration tests need Docker; start it and run them again.")
    with postgres_server() as server:
        yield create_template(server)


@pytest.fixture(scope="module", autouse=True)
def own_database(template_database):
    with cloned_database(template_database) as url:
        yield url
