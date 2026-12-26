import asyncio

from sqlalchemy import select

from features.agent.internal.repository import AgentRepository
from features.agent.models import AgentRun, RunStatus
from tests.shared.data import save_queued_run
from tests.shared.database import run_overlapping


def test_only_one_of_two_workers_gets_the_run():
    repository = AgentRepository()

    async def scenario():
        run_id = await save_queued_run()
        attempts = await run_overlapping(
            select(AgentRun.id).where(AgentRun.id == run_id).with_for_update(),
            repository.claim_run(run_id, "worker-a", 90),
            repository.claim_run(run_id, "worker-b", 90),
        )
        return attempts, await repository.get_run(run_id)

    attempts, run = asyncio.run(scenario())

    assert sorted(attempts, key=str) == [1, None]
    assert run.status == RunStatus.RUNNING
    assert run.claimed_by == ("worker-a" if attempts[0] == 1 else "worker-b")
    assert run.attempt_count == 1
