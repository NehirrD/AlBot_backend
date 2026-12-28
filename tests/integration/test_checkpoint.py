import asyncio
from uuid import uuid4

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import DBAPIError

from core.database import SessionLocal
from features.agent.internal.context_dossier import ContextDossier
from features.agent.internal.fsm import Step
from features.agent.internal.repository import AgentRepository, ClaimLostError
from features.agent.models import AgentRun, ContextLog, Recommendation, RunStatus
from features.catalog.models import Product
from features.chat.models import ChatMessage, MessageRole
from tests.shared.data import save_queued_run

repository = AgentRepository()


async def claimed_run(worker: str, lease_seconds: int = 90) -> ContextDossier:
    """A run that this worker claimed and finished, but did not save yet."""
    run_id = await save_queued_run()
    await repository.claim_run(run_id, worker, lease_seconds)
    dossier = await repository.load_dossier(run_id)
    dossier.claim_id = worker
    dossier.add("step_finished", "orchestrator", Step.RANK, public_message="İşte 2 laptop:")
    dossier.add("run_completed", "orchestrator", Step.DONE)
    return dossier


def recommendations(last_score: float = 80) -> list[dict]:
    return [
        {
            "rank": rank,
            "score": score,
            "reason": "iyi",
            # Products are saved in the order of their ids, so the last score comes last.
            "product": {"id": f"{rank}-{uuid4()}", "title": f"Laptop {rank}", "price": 1000},
        }
        for rank, score in ((1, 90), (2, last_score))
    ]


async def save_final(dossier: ContextDossier, recs: list[dict]) -> None:
    await repository.save_checkpoint(
        dossier, status=RunStatus.COMPLETED, finished=True, recommendations=recs
    )


async def stored(dossier: ContextDossier, recs: list[dict]) -> dict:
    """Everything the final checkpoint writes, as it is in the database now."""
    external_ids = [r["product"]["id"] for r in recs]
    async with SessionLocal() as db:
        run = await db.get_one(AgentRun, dossier.run_id)
        return {
            "status": run.status,
            "claimed_by": run.claimed_by,
            "finished": run.finished_at is not None,
            "snapshot": run.context_snapshot,
            "journal": (
                await db.scalars(
                    select(ContextLog.kind)
                    .where(ContextLog.run_id == run.id)
                    .order_by(ContextLog.seq)
                )
            ).all(),
            "messages": (
                await db.scalars(
                    select(ChatMessage.role)
                    .where(ChatMessage.session_id == run.session_id)
                    .order_by(ChatMessage.sequence)
                )
            ).all(),
            "ranks": (
                await db.scalars(
                    select(Recommendation.rank)
                    .where(Recommendation.run_id == run.id)
                    .order_by(Recommendation.rank)
                )
            ).all(),
            "products": await db.scalar(
                select(func.count()).where(Product.external_id.in_(external_ids))
            ),
        }


def test_a_worker_that_lost_its_claim_writes_nothing():
    recs = recommendations()

    async def scenario():
        dossier = await claimed_run("old-worker", lease_seconds=-1)  # its lease is already over
        assert await repository.claim_run(dossier.run_id, "new-worker", 90) == 2
        before = await stored(dossier, recs)
        with pytest.raises(ClaimLostError):
            await save_final(dossier, recs)
        return before, await stored(dossier, recs)

    before, after = asyncio.run(scenario())

    assert after == before
    assert (after["status"], after["claimed_by"]) == (RunStatus.RUNNING, "new-worker")
    assert after["messages"] == [MessageRole.USER]


def test_the_final_checkpoint_is_saved_completely_or_not_at_all():
    good = recommendations()
    broken = recommendations(last_score=100_000)  # does not fit into Numeric(5, 2)

    async def scenario():
        dossier = await claimed_run("worker")
        before = await stored(dossier, broken)
        # The bad score is the last thing written, after the status, message and journal.
        with pytest.raises(DBAPIError):
            await save_final(dossier, broken)
        after_error = await stored(dossier, broken)
        await save_final(dossier, good)
        return before, after_error, await stored(dossier, good)

    before, after_error, saved = asyncio.run(scenario())

    assert after_error == before
    assert before["status"] == RunStatus.RUNNING and before["products"] == 0

    assert saved["status"] == RunStatus.COMPLETED and saved["finished"]
    assert saved["journal"] == ["user_message", "step_finished", "run_completed"]
    assert saved["messages"] == [MessageRole.USER, MessageRole.ASSISTANT]
    assert saved["ranks"] == [1, 2]
    assert saved["products"] == 2
