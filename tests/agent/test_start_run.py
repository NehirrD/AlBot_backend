"""AgentFacade.start_run and POST /agent/runs: check, store, publish. No DB, no real RabbitMQ."""
import asyncio
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from faststream.rabbit.testing import TestRabbitBroker

from core.exceptions import ValidationError
from core.rabbitmq import AGENT_RUNS_QUEUE, RunPublisher, RunRequested, create_broker
from features.agent import registration
from features.auth.dependencies import CurrentUser, get_current_user
from tests.agent.fakes import FakePublisher, FakeRepository, FakeSessions, make_facade

USER = CurrentUser(sub="u1", email="u1@example.com", roles={"user"})


def test_start_run_publishes_run_requested_with_the_run_id():
    # A fresh broker with a test subscriber standing in for the worker.
    broker = create_broker()
    received: list[RunRequested] = []

    @broker.subscriber(AGENT_RUNS_QUEUE)
    async def fake_worker(message: RunRequested) -> None:
        received.append(message)

    repository = FakeRepository()
    facade = make_facade(repository=repository, publisher=RunPublisher(broker))

    async def scenario() -> dict:
        async with TestRabbitBroker(broker):
            result = await facade.start_run(USER, "16 GB RAM laptop")
            # The message carries only the run id. (The mock only exists inside the test broker.)
            fake_worker.mock.assert_called_once_with({"run_id": str(result["run_id"])})
            return result

    result = asyncio.run(scenario())

    run_id = result["run_id"]
    assert result["status"] == "queued"
    assert isinstance(result["session_id"], UUID)
    assert received == [RunRequested(run_id=run_id)]
    # The user's message is stored with the job so the worker can rebuild the dossier.
    assert repository.messages[run_id] == "16 GB RAM laptop"


def test_start_run_reuses_the_given_session_id():
    sessions = FakeSessions()
    session_id = uuid4()

    result = asyncio.run(make_facade(sessions=sessions).start_run(USER, "laptop", session_id))

    assert result["session_id"] == session_id
    assert sessions.calls == [("u1", "u1@example.com", session_id)]


def test_ingress_block_publishes_nothing_and_creates_nothing():
    repository, publisher, sessions = FakeRepository(), FakePublisher(), FakeSessions()
    facade = make_facade(repository=repository, publisher=publisher, sessions=sessions, max_chars=10)

    with pytest.raises(ValidationError, match="too long"):
        asyncio.run(facade.start_run(USER, "x" * 11))

    assert publisher.published == []
    assert repository.jobs == {}
    assert sessions.calls == []


def test_publish_failure_marks_the_run_failed():
    class BrokenPublisher:
        async def publish(self, run_id):
            raise ConnectionError("rabbitmq down")

    repository = FakeRepository()
    facade = make_facade(repository=repository, publisher=BrokenPublisher())

    with pytest.raises(ConnectionError):
        asyncio.run(facade.start_run(USER, "laptop"))

    [(run_id, error)] = repository.failed
    assert repository.jobs[run_id].status.value == "failed"
    assert "could not queue run" in error


def _override(facade):
    import main

    main.app.dependency_overrides[get_current_user] = lambda: USER
    main.app.dependency_overrides[registration.get_agent_facade] = lambda: facade
    return main.app


def test_post_runs_returns_202_with_run_id_and_session_id():
    publisher = FakePublisher()
    app = _override(make_facade(publisher=publisher))
    try:
        # No `with TestClient(...)`: the lifespan (real RabbitMQ connect) must not run.
        response = TestClient(app).post("/agent/runs", json={"message": "laptop", "session_id": None})
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 202
    body = response.json()
    assert body["status"] == "queued"
    assert publisher.published == [UUID(body["run_id"])]
    assert UUID(body["session_id"])


def test_post_runs_returns_422_when_ingress_blocks():
    publisher = FakePublisher()
    app = _override(make_facade(publisher=publisher, max_chars=10))
    try:
        response = TestClient(app).post("/agent/runs", json={"message": "x" * 11})
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 422
    assert publisher.published == []
