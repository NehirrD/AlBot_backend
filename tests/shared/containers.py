"""The containers of the integration tests. They use random ports and are removed at the end."""

from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import URL, make_url
from testcontainers.community.postgres import PostgresContainer
from testcontainers.core.docker_client import DockerClient

from tests.shared.database_guard import allow_database_server

POSTGRES_IMAGE = "postgres:16"  # the version in docker-compose.yml


def docker_problem() -> str | None:
    """Why containers cannot run here, or None when they can."""
    try:
        DockerClient().client.ping()
    except Exception as error:  # the type depends on the platform and on how Docker is off
        return f"Docker is not running ({type(error).__name__})"
    return None


@contextmanager
def postgres_server() -> Iterator[URL]:
    """Starts an empty PostgreSQL and yields the address of its maintenance database."""
    container = PostgresContainer(
        POSTGRES_IMAGE, username="test", password="test", dbname="postgres", driver="asyncpg"
    ).with_command("postgres -c fsync=off")  # faster; the data does not have to survive a crash
    with container:
        url = make_url(container.get_connection_url())
        with allow_database_server(url.host, url.port):
            yield url
