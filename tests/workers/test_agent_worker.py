"""agent_worker: claim, run, ack/reject decisions and the dead-letter consumer.

The handler logic is tested by calling ``process_*`` directly with fakes. Two
tests also push a message through FastStream's in-memory ``TestRabbitBroker``
to check the subscriber wiring. Nothing here talks to RabbitMQ or PostgreSQL.
"""

import asyncio
import json

import pytest
from faststream.exceptions import RejectMessage
from faststream.rabbit.testing import TestRabbitBroker

from core.rabbitmq import AGENT_RUNS_DLQ, AGENT_RUNS_DLX, AGENT_RUNS_QUEUE
from features.agent.facade import LEASE_SECONDS
from features.agent.models import RunStatus
from tests.agent.fakes import FakeOrchestrator, FakeRepository, make_facade
from workers import agent_worker

WORKER = "host-a:123"


def _body(run_id) -> bytes:
    return json.dumps({"run_id": str(run_id)}).encode()


def test_runs_the_orchestrator_when_the_claim_succeeds():
    repository, orchestrator = FakeRepository(), FakeOrchestrator()
    run_id = repository.add_run()
    facade = make_facade(repository=repository, orchestrator=orchestrator)

    asyncio.run(agent_worker.process_run_requested(_body(run_id), facade, WORKER))  # returns = ack

    assert repository.claims == [(run_id, WORKER, LEASE_SECONDS)]
    assert orchestrator.ran == [run_id]
    assert repository.failed == []


def test_skips_and_acks_when_the_claim_fails():
    repository, orchestrator = FakeRepository(claim_succeeds=False), FakeOrchestrator()
    run_id = repository.add_run(RunStatus.RUNNING)  # another worker holds a valid lease
    facade = make_facade(repository=repository, orchestrator=orchestrator)

    asyncio.run(
        agent_worker.process_run_requested(_body(run_id), facade, WORKER)
    )  # no exception = ack

    assert orchestrator.ran == []
    assert repository.failed == []  # the other worker's run is left alone


def test_unknown_run_is_permanent_marks_failed_and_acks():
    repository, orchestrator = FakeRepository(), FakeOrchestrator()
    facade = make_facade(repository=repository, orchestrator=orchestrator)
    missing = repository.add_run()
    del repository.runs[missing]

    asyncio.run(
        agent_worker.process_run_requested(_body(missing), facade, WORKER)
    )  # no exception = ack

    assert orchestrator.ran == []
    [(run_id, error)] = repository.failed
    assert run_id == missing and "not found" in error


def test_invalid_payload_is_acked_without_touching_anything():
    repository, orchestrator = FakeRepository(), FakeOrchestrator()
    facade = make_facade(repository=repository, orchestrator=orchestrator)

    asyncio.run(agent_worker.process_run_requested(b'{"run_id": "not-a-uuid"}', facade, WORKER))
    asyncio.run(agent_worker.process_run_requested(b"garbage", facade, WORKER))

    assert repository.claims == [] and repository.failed == [] and orchestrator.ran == []


def test_transient_error_rejects_with_requeue_and_releases_the_lease():
    repository = FakeRepository()
    run_id = repository.add_run()
    facade = make_facade(
        repository=repository, orchestrator=FakeOrchestrator(error=ConnectionError("db down"))
    )

    with pytest.raises(RejectMessage) as excinfo:
        asyncio.run(agent_worker.process_run_requested(_body(run_id), facade, WORKER))

    assert excinfo.value.extra_options == {"requeue": True}
    assert repository.released == [(run_id, WORKER)]  # so the redelivery can claim it again
    assert repository.failed == []


def test_dead_letter_marks_the_run_failed():
    repository = FakeRepository()
    run_id = repository.add_run(RunStatus.RUNNING)
    facade = make_facade(repository=repository)

    asyncio.run(agent_worker.process_dead_letter(_body(run_id), facade))

    assert repository.failed == [(run_id, "dead-lettered after max deliveries")]
    assert repository.runs[run_id].status == RunStatus.FAILED


def test_dead_letter_retries_when_the_database_is_down():
    class DownRepository(FakeRepository):
        async def fail_run(self, run_id, error):
            raise ConnectionError("db down")

    repository = DownRepository()
    facade = make_facade(repository=repository)

    with pytest.raises(RejectMessage):
        asyncio.run(agent_worker.process_dead_letter(_body(repository.add_run()), facade))


def test_subscribers_listen_to_the_declared_topology():
    subscribers = {s.queue.name: s for s in agent_worker.broker.subscribers}

    assert set(subscribers) == {AGENT_RUNS_QUEUE.name, AGENT_RUNS_DLQ.name}
    assert subscribers[AGENT_RUNS_DLQ.name].exchange == AGENT_RUNS_DLX
    assert AGENT_RUNS_QUEUE.arguments == {
        "x-queue-type": "quorum",
        "x-delivery-limit": 5,
        "x-dead-letter-exchange": "agent_runs.dlx",
    }
    assert agent_worker.broker.subscribers[0].channel.prefetch_count == 1


def test_message_through_test_broker_runs_the_orchestrator(monkeypatch):
    repository, orchestrator = FakeRepository(), FakeOrchestrator()
    run_id = repository.add_run()
    monkeypatch.setattr(
        agent_worker,
        "get_facade",
        lambda: make_facade(repository=repository, orchestrator=orchestrator),
    )

    async def scenario():
        async with TestRabbitBroker(agent_worker.broker) as broker:
            await broker.publish({"run_id": str(run_id)}, queue=AGENT_RUNS_QUEUE)
            # The handler mock only exists while the test broker is active.
            agent_worker.on_run_requested.mock.assert_called_once_with({"run_id": str(run_id)})

    asyncio.run(scenario())

    assert orchestrator.ran == [run_id]
    assert repository.claims[0][1] == agent_worker.worker_id()


def test_message_through_test_broker_on_dlq_marks_failed(monkeypatch):
    repository = FakeRepository()
    run_id = repository.add_run(RunStatus.RUNNING)
    monkeypatch.setattr(agent_worker, "get_facade", lambda: make_facade(repository=repository))

    async def scenario():
        async with TestRabbitBroker(agent_worker.broker) as broker:
            await broker.publish({"run_id": str(run_id)}, exchange=AGENT_RUNS_DLX)

    asyncio.run(scenario())

    assert repository.failed == [(run_id, "dead-lettered after max deliveries")]
