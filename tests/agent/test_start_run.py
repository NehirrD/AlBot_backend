"""AgentFacade.start_run, POST /agent/runs and the ownership checks of the run endpoints.

No DB, no real RabbitMQ.
"""

import asyncio
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from faststream.rabbit.testing import TestRabbitBroker

from core.exceptions import ConflictError, NotFoundError, ValidationError
from core.rabbitmq import AGENT_RUNS_QUEUE, RunPublisher, RunRequested, create_broker
from features.agent import registration
from features.agent.models import RunStatus
from features.auth.dependencies import CurrentUser, get_current_user
from tests.agent.fakes import (
    FakeOrchestrator,
    FakePublisher,
    FakeRepository,
    FakeSessions,
    make_facade,
)

USER = CurrentUser(sub="u1", email="u1@example.com", roles={"user"})
STRANGER = CurrentUser(sub="u2", email="u2@example.com", roles={"user"})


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
    facade = make_facade(
        repository=repository, publisher=publisher, sessions=sessions, max_chars=10
    )

    with pytest.raises(ValidationError, match="too long"):
        asyncio.run(facade.start_run(USER, "x" * 11))

    assert publisher.published == []
    assert repository.runs == {}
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
    assert repository.runs[run_id].status.value == "failed"
    assert "could not queue run" in error


def _override(facade, user: CurrentUser = USER):
    import main

    main.app.dependency_overrides[get_current_user] = lambda: user
    main.app.dependency_overrides[registration.get_agent_facade] = lambda: facade
    return main.app


def test_post_runs_returns_202_with_run_id_and_session_id():
    publisher = FakePublisher()
    app = _override(make_facade(publisher=publisher))
    try:
        # No `with TestClient(...)`: the lifespan (real RabbitMQ connect) must not run.
        response = TestClient(app).post(
            "/agent/runs", json={"message": "laptop", "session_id": None}
        )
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


# ---- ownership of the run endpoints: a stranger gets 404 (never 403) ----


def _owned_run(status: RunStatus = RunStatus.QUEUED):
    repository = FakeRepository()
    run_id = repository.add_run(status=status, owner="u1")
    orchestrator = FakeOrchestrator()
    facade = make_facade(repository=repository, orchestrator=orchestrator)
    return facade, orchestrator, run_id


def test_owner_can_read_job_events_and_result():
    facade, _, run_id = _owned_run()

    assert asyncio.run(facade.get_run(run_id, "u1")).id == run_id
    assert asyncio.run(facade.get_run_events(run_id, "u1")) == []
    assert asyncio.run(facade.get_run_result(run_id, "u1")).recommendations == []


@pytest.mark.parametrize("call", ["get_run", "get_run_events", "get_run_result", "resume_run"])
def test_stranger_gets_not_found(call):
    facade, _, run_id = _owned_run(status=RunStatus.FAILED)

    with pytest.raises(NotFoundError):
        asyncio.run(getattr(facade, call)(run_id, "u2"))


@pytest.mark.parametrize("call", ["get_run", "get_run_events", "get_run_result", "resume_run"])
def test_unknown_run_gets_not_found(call):
    facade, _, _ = _owned_run()

    with pytest.raises(NotFoundError):
        asyncio.run(getattr(facade, call)(uuid4(), "u1"))


def test_stranger_resume_does_not_run_the_orchestrator():
    facade, orchestrator, run_id = _owned_run(status=RunStatus.FAILED)

    with pytest.raises(NotFoundError):
        asyncio.run(facade.resume_run(run_id, "u2"))

    assert orchestrator.ran == []


def test_stranger_cannot_learn_that_a_run_is_completed():
    # Ownership is checked before status: a stranger gets 404, not 409.
    facade, _, run_id = _owned_run(status=RunStatus.COMPLETED)

    with pytest.raises(NotFoundError):
        asyncio.run(facade.resume_run(run_id, "u2"))


def test_owner_resume_works_and_completed_run_is_refused():
    facade, orchestrator, run_id = _owned_run(status=RunStatus.FAILED)
    result = asyncio.run(facade.resume_run(run_id, "u1"))
    assert result["run_id"] == run_id
    assert orchestrator.ran == [run_id]

    facade, _, run_id = _owned_run(status=RunStatus.COMPLETED)
    with pytest.raises(ConflictError):
        asyncio.run(facade.resume_run(run_id, "u1"))


@pytest.mark.parametrize(
    "method,path",
    [
        ("get", "/agent/runs/{id}"),
        ("get", "/agent/runs/{id}/history"),
        ("get", "/agent/runs/{id}/result"),
        ("post", "/agent/runs/{id}/resume"),
    ],
)
def test_stranger_gets_404_over_http(method, path):
    facade, _, run_id = _owned_run(status=RunStatus.FAILED)
    app = _override(facade, STRANGER)
    try:
        response = getattr(TestClient(app), method)(path.format(id=run_id))
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 404


@pytest.mark.parametrize("path", ["/agent/runs/{id}", "/agent/runs/{id}/result"])
def test_owner_gets_200_over_http(path):
    facade, _, run_id = _owned_run()
    app = _override(facade)  # USER owns the run
    try:
        response = TestClient(app).get(path.format(id=run_id))
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 200
    assert response.json()["id"] == str(run_id)
