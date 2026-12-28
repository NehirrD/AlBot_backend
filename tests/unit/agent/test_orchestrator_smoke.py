import asyncio

import pytest

from features.agent.internal.context_dossier import ContextDossier
from features.agent.internal.fsm import Step
from features.agent.internal.gateways import FakeDataset, StepContext
from features.agent.internal.llm_client import LLMCallFailed, LLMCallMetrics
from features.agent.internal.orchestrator import Orchestrator
from features.agent.internal.repository import CheckpointError, ClaimLostError
from features.agent.internal.run_state import RunState
from features.agent.steps.collect import CollectStep
from features.agent.steps.plan import PlanStep
from features.agent.steps.rank import RankStep
from features.agent.steps.validate import ValidateStep
from tests.shared.data import make_dossier
from tests.shared.fakes import FakeLLM, JournalRepository, make_orchestrator, no_progress


def test_orchestrator_runs_to_done_with_recommendations():
    dossier = make_dossier()

    final = asyncio.run(make_orchestrator().run(dossier))

    assert final == Step.DONE
    recs = dossier.state.recommendations
    assert [r["product_id"] for r in recs] == ["2", "1"]
    assert recs[0]["rank"] == 1


def test_resume_continues_from_snapshot_step():
    dossier = make_dossier()
    dossier.state = RunState(
        current_step=Step.VALIDATE,
        filters={
            "use_case": "gaming",
            "requirements": {"min_ram_gb": 16, "gpu": "dedicated"},
            "max_price": 50000,
        },
        product_ids=["1", "2", "3", "4", "5", "6"],
    )

    final = asyncio.run(make_orchestrator().run(dossier))

    started = [e["step"] for e in dossier.events if e["kind"] == "step_started"]
    assert final == Step.DONE
    assert started == ["validate", "rank"]


class FailingLLM(FakeLLM):
    async def plan(self, query: str) -> dict:
        raise RuntimeError("llm down")


class FailingCallLLM(FakeLLM):
    """The request reaches the LLM layer but fails there (e.g. a timeout)."""

    async def ask_json(self, model, system, user, schema, temperature=None):
        calls = [
            LLMCallMetrics(
                alias=model, model=None, prompt_tokens=None, completion_tokens=None, duration_ms=50
            )
        ]
        raise LLMCallFailed("LLM request failed (albot-cheap): timeout", calls) from TimeoutError()


def test_failure_keeps_current_step_and_sets_status():
    repo = JournalRepository()
    dossier = make_dossier()

    final = asyncio.run(make_orchestrator(FailingLLM(), repo).run(dossier))

    last = repo.checkpoints[-1]
    assert final == Step.FAILED
    assert last["status"].value == "failed"
    assert last["current_step"] is None
    assert last["snapshot_step"] == Step.PLAN
    assert last["events"] == ["error", "run_failed"]


def test_step_finish_advances_current_step_in_same_checkpoint():
    repo = JournalRepository()
    dossier = make_dossier()

    asyncio.run(make_orchestrator(FakeLLM(), repo).run(dossier))

    plan_done = next(c for c in repo.checkpoints if "step_finished" in c["events"])
    assert plan_done["current_step"] == "collect"


def test_recommendations_are_saved_together_with_the_completed_status():
    repo = JournalRepository()

    asyncio.run(make_orchestrator(FakeLLM(), repo).run(make_dossier()))

    [last] = [c for c in repo.checkpoints if c["recommendations"] is not None]
    assert last is repo.checkpoints[-1]
    assert last["status"].value == "completed" and last["events"] == ["run_completed"]
    assert len(last["recommendations"]) == 2


class LoopingValidateStep(ValidateStep):
    """Runs the real VALIDATE but always asks to go back to PLAN."""

    async def run(self, context_dossier, ctx, progress):
        result = await super().run(context_dossier, ctx, progress)
        result.next = Step.PLAN
        return result


def _looping_orchestrator(llm=None) -> Orchestrator:
    return make_orchestrator(
        llm, steps=[PlanStep(), CollectStep(), LoopingValidateStep(), RankStep()]
    )


def test_replan_limit_stops_the_loop_and_goes_to_rank():
    dossier = make_dossier()

    final = asyncio.run(_looping_orchestrator().run(dossier))

    plans = [e for e in dossier.events if e["kind"] == "step_started" and e["step"] == "plan"]
    assert final == Step.DONE
    assert len(plans) == 3  # first plan + 2 re-plans
    assert dossier.state.replan_count == 2
    assert dossier.state.round == 3
    assert any(e["kind"] == "limit_reached" for e in dossier.events)
    assert dossier.state.recommendations  # RANK ran with the products it had


def test_cost_cap_blocks_replanning_at_once():
    dossier = make_dossier()
    dossier.state.cost_usd = 1.0

    final = asyncio.run(_looping_orchestrator().run(dossier))

    plans = [e for e in dossier.events if e["kind"] == "step_started" and e["step"] == "plan"]
    assert final == Step.DONE
    assert len(plans) == 1
    assert dossier.state.replan_count == 0


class StrictThenLooseLLM(FakeLLM):
    """The first plan is too strict (no product passes), the re-plan is looser."""

    def __init__(self):
        super().__init__()
        self.replan_calls: list[tuple[dict, int, int]] = []

    async def plan(self, query: str) -> dict:
        raw = await super().plan(query)
        raw["requirements"] = {"min_ram_gb": 32, "gpu": "dedicated"}
        return raw

    async def replan(self, query: str, filters: dict, passed: int, total: int) -> dict:
        self.replan_calls.append((filters, passed, total))
        return await super().replan(query, filters, passed, total)


def test_too_few_valid_products_triggers_one_replan_with_looser_filters():
    llm = StrictThenLooseLLM()
    dossier = make_dossier()

    final = asyncio.run(make_orchestrator(llm).run(dossier))

    plans = [e for e in dossier.events if e["kind"] == "step_started" and e["step"] == "plan"]
    [(old_filters, passed, total)] = llm.replan_calls
    assert final == Step.DONE
    assert len(plans) == 2
    assert dossier.state.replan_count == 1
    assert old_filters["requirements"]["min_ram_gb"] == 32  # the LLM saw the old filters
    assert (passed, total) == (0, 6)
    assert sorted(dossier.state.valid_ids) == ["1", "2"]  # 2 passed with the looser filters
    assert not any(e["kind"] == "limit_reached" for e in dossier.events)


def _validate_dossier(min_ram: int) -> ContextDossier:
    dossier = make_dossier()
    dossier.state = RunState(
        current_step=Step.VALIDATE,
        filters={
            "use_case": "gaming",
            "requirements": {"min_ram_gb": min_ram, "gpu": "dedicated"},
            "max_price": 50000,
        },
        product_ids=["1", "2", "3", "4", "5", "6"],
    )
    return dossier


def test_validate_asks_for_replan_when_fewer_than_two_products_pass():
    ctx = StepContext(llm=FakeLLM(), dataset=FakeDataset())

    result = asyncio.run(ValidateStep().run(_validate_dossier(min_ram=32), ctx, no_progress))

    assert result.next == Step.PLAN


def test_validate_goes_on_to_rank_when_two_products_pass():
    ctx = StepContext(llm=FakeLLM(), dataset=FakeDataset())

    result = asyncio.run(ValidateStep().run(_validate_dossier(min_ram=16), ctx, no_progress))

    assert result.next is None


def test_missing_step_fails_the_run_with_a_clear_error():
    repo = JournalRepository()
    steps = [PlanStep(), CollectStep(), ValidateStep()]  # no RANK

    final = asyncio.run(make_orchestrator(repository=repo, steps=steps).run(make_dossier()))

    last = repo.checkpoints[-1]
    assert final == Step.FAILED
    assert last["status"].value == "failed"
    assert last["last_error"] == "Step rank is not implemented"
    assert last["events"] == ["decision", "run_failed"]


@pytest.mark.parametrize("error", [ConnectionError("db down"), ClaimLostError("not ours")])
def test_a_checkpoint_error_stops_the_run_without_failing_it(error):
    """The run can continue later from its last checkpoint, so it must not be marked failed."""

    class BrokenRepository(JournalRepository):
        async def save_checkpoint(self, dossier, **values):
            if len(self.checkpoints) == 3:  # inside the PLAN step
                raise error
            await super().save_checkpoint(dossier, **values)

    repo = BrokenRepository()

    with pytest.raises(CheckpointError) as raised:
        asyncio.run(make_orchestrator(FakeLLM(), repo).run(make_dossier()))

    assert isinstance(raised.value, ClaimLostError) == isinstance(error, ClaimLostError)
    assert len(repo.checkpoints) == 3
    assert all(c["status"] is None or c["status"].value == "running" for c in repo.checkpoints)


def test_each_llm_call_is_journaled_in_the_step_checkpoint():
    repo = JournalRepository()
    dossier = make_dossier()

    asyncio.run(make_orchestrator(FakeLLM(), repo).run(dossier))

    calls = [e for e in dossier.events if e["kind"] == "llm_call"]
    assert [(e["actor"], e["step"]) for e in calls] == [
        ("llm_cheap", "plan"),
        ("llm_strong", "rank"),
    ]
    assert calls[0]["data"]["prompt_tokens"] == 12
    assert calls[0]["public_message"] is None  # internal row: never published
    # each llm_call row is saved in the same checkpoint as its step_finished row
    finished = [c["events"] for c in repo.checkpoints if "step_finished" in c["events"]]
    assert finished[0] == ["llm_call", "step_finished"]  # plan
    assert finished[-1] == ["llm_call", "step_finished"]  # rank


def test_llm_cost_is_added_to_the_run_state():
    dossier = make_dossier()

    asyncio.run(make_orchestrator(FakeLLM(cost_usd=0.01), JournalRepository()).run(dossier))

    assert dossier.state.cost_usd == pytest.approx(0.02)  # plan + rank


def test_missing_llm_cost_counts_as_zero():
    dossier = make_dossier()

    asyncio.run(make_orchestrator().run(dossier))

    assert dossier.state.cost_usd == 0.0


def test_llm_cost_feeds_the_cost_cap():
    # every LLM call costs more than the cap, so the first VALIDATE -> PLAN is blocked
    dossier = make_dossier()
    orchestrator = _looping_orchestrator(FakeLLM(cost_usd=0.6))

    final = asyncio.run(orchestrator.run(dossier))

    plans = [e for e in dossier.events if e["kind"] == "step_started" and e["step"] == "plan"]
    limits = [e["summary"] for e in dossier.events if e["kind"] == "limit_reached"]
    assert final == Step.DONE
    assert len(plans) == 1
    assert limits and limits[0].startswith("cost cap reached")


def test_failed_llm_call_is_journaled_before_the_error():
    repo = JournalRepository()
    dossier = make_dossier()

    final = asyncio.run(make_orchestrator(FailingCallLLM(), repo).run(dossier))

    assert final == Step.FAILED
    assert repo.checkpoints[-1]["events"] == ["llm_call", "error", "run_failed"]
    call = next(e for e in dossier.events if e["kind"] == "llm_call")
    assert call["actor"] == "llm_cheap"
    assert call["summary"] == "LLM request failed"
    assert call["data"]["model"] is None and call["data"]["duration_ms"] == 50


def test_llm_call_row_records_the_model_that_answered():
    dossier = make_dossier()

    asyncio.run(make_orchestrator().run(dossier))

    call = next(e for e in dossier.events if e["kind"] == "llm_call")
    assert call["data"]["alias"] == "albot-cheap"
    assert call["data"]["model"] == "provider/albot-cheap"
