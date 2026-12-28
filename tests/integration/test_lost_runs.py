import asyncio
from datetime import timedelta

from features.agent.internal.repository import AgentRepository
from features.agent.models import RunStatus
from tests.shared.data import save_run
from tests.shared.fakes import FakePublisher

EXPIRED = timedelta(seconds=-1)
VALID = timedelta(minutes=5)


def test_the_sweep_takes_only_runs_whose_lease_ran_out():
    repository, publisher = AgentRepository(), FakePublisher()

    async def scenario():
        lost = [await save_run(status, EXPIRED) for status in (RunStatus.RUNNING, RunStatus.QUEUED)]
        others = [
            await save_run(RunStatus.RUNNING, VALID),
            await save_run(RunStatus.QUEUED, VALID),
            await save_run(RunStatus.RUNNING, None),  # run-demo
            await save_run(RunStatus.COMPLETED, EXPIRED),
        ]
        before = [await repository.get_run(run_id) for run_id in others]
        await repository.requeue_lost_runs(300, publisher.publish)
        after = [await repository.get_run(run_id) for run_id in others]
        return lost, [await repository.get_run(run_id) for run_id in lost], before, after

    lost, requeued, before, after = asyncio.run(scenario())

    assert sorted(publisher.published) == sorted(lost)
    for run in requeued:
        assert (run.status, run.claimed_by) == (RunStatus.QUEUED, None)
        assert run.lease_until > run.updated_at  # has time to be claimed again
    for old, new in zip(before, after, strict=True):
        assert (new.status, new.claimed_by, new.lease_until) == (
            old.status,
            old.claimed_by,
            old.lease_until,
        )


def test_two_sweeps_at_once_publish_every_run_once():
    repository, publisher = AgentRepository(), FakePublisher()

    async def scenario():
        lost = [await save_run(RunStatus.RUNNING, EXPIRED) for _ in range(3)]
        first_is_publishing, second_is_done = asyncio.Event(), asyncio.Event()

        async def publish_slowly(run_id):
            # The first sweep has locked its runs and not committed yet. It stays there
            # until the second sweep has finished.
            first_is_publishing.set()
            await second_is_done.wait()
            await publisher.publish(run_id)

        async with asyncio.timeout(10):  # a second sweep that waits for the locks ends here
            async with asyncio.TaskGroup() as group:
                first = group.create_task(repository.requeue_lost_runs(300, publish_slowly))
                await first_is_publishing.wait()
                second = await repository.requeue_lost_runs(300, publisher.publish)
                second_is_done.set()
        return lost, first.result(), second

    lost, first, second = asyncio.run(scenario())

    assert sorted(first) == sorted(lost)
    assert second == []
    assert sorted(publisher.published) == sorted(lost)
