"""Heartbeat, attempts and claim ownership in AgentFacade.execute_run (fakes, no database)."""

import asyncio

import pytest

from features.agent import facade as facade_module
from features.agent.internal.fsm import Step
from features.agent.internal.repository import ClaimLostError
from features.agent.models import RunStatus
from tests.unit.agent.fakes import FakeOrchestrator, FakeProgressBus, FakeRepository, make_facade

WORKER = "host-a:123"


class SlowOrchestrator(FakeOrchestrator):
    """One step that takes many heartbeats."""

    def __init__(self, seconds: float):
        super().__init__()
        self.seconds = seconds

    async def run(self, dossier, start=None):
        await asyncio.sleep(self.seconds)
        return await super().run(dossier, start)


@pytest.fixture(autouse=True)
def short_intervals(monkeypatch):
    monkeypatch.setattr(facade_module, "HEARTBEAT_SECONDS", 0.02)
    monkeypatch.setattr(facade_module, "LEASE_SECONDS", 0.1)


def execute(repository, orchestrator, times: int = 1, **kwargs):
    run_id = repository.add_run()
    facade = make_facade(repository=repository, orchestrator=orchestrator, **kwargs)

    async def scenario():
        return [await facade.execute_run(run_id, WORKER) for _ in range(times)]

    return asyncio.run(scenario()), run_id


def test_a_step_longer_than_the_lease_keeps_the_claim():
    repository, orchestrator = FakeRepository(), SlowOrchestrator(0.3)

    [final], _ = execute(repository, orchestrator)

    assert final == Step.DONE
    assert repository.renewals >= 5


def test_a_lost_claim_stops_the_run():
    repository, orchestrator = FakeRepository(), SlowOrchestrator(5)
    repository.lease_ok = False

    [final], _ = execute(repository, orchestrator)

    assert final is None
    assert orchestrator.ran == []  # cancelled in the middle of the step
    assert repository.released == [] and repository.failed == []


def test_failed_renewals_do_not_stop_the_run_while_the_lease_is_valid():
    repository, orchestrator = FakeRepository(), SlowOrchestrator(0.05)
    repository.lease_ok = ConnectionError("db down")

    [final], _ = execute(repository, orchestrator)

    assert final == Step.DONE
    assert repository.renewals >= 1


def test_renewals_that_fail_for_longer_than_the_lease_stop_the_run():
    repository, orchestrator = FakeRepository(), SlowOrchestrator(5)
    repository.lease_ok = ConnectionError("db down")

    [final], _ = execute(repository, orchestrator)

    assert final is None
    assert orchestrator.ran == []


def test_a_checkpoint_refused_by_the_database_is_a_lost_claim():
    repository = FakeRepository()

    [final], _ = execute(repository, FakeOrchestrator(error=ClaimLostError("not ours")))

    assert final is None
    assert repository.released == [] and repository.failed == []


def test_every_attempt_has_its_own_claim_id():
    repository = FakeRepository()

    execute(repository, FakeOrchestrator(), times=2)

    first, second = (claim_id for _, claim_id, _ in repository.claims)
    assert first != second


def test_the_run_is_failed_after_three_attempts_and_sse_clients_are_told():
    repository, orchestrator, bus = FakeRepository(), FakeOrchestrator(), FakeProgressBus()

    finals, run_id = execute(repository, orchestrator, times=4, progress_bus=bus)

    assert finals[-1] == Step.FAILED
    assert len(orchestrator.ran) == 3
    assert repository.runs[run_id].status == RunStatus.FAILED
    [(_, event)] = bus.published
    assert event["event"] == "failed"


def test_shutdown_in_the_middle_of_a_run_releases_the_claim():
    repository = FakeRepository()
    run_id = repository.add_run()
    facade = make_facade(repository=repository, orchestrator=SlowOrchestrator(5))

    async def scenario():
        task = asyncio.create_task(facade.execute_run(run_id, WORKER))
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(scenario())

    assert repository.released == [(run_id, repository.claims[0][1])]
