import asyncio
from uuid import uuid4

from features.agent.internal.context_dossier import ContextDossier
from features.agent.internal.fsm import Step
from features.agent.internal.gateways import StepContext, FakeDataset
from features.agent.internal.orchestrator import Orchestrator
from features.agent.steps.collect import CollectStep
from features.agent.steps.plan import PlanStep
from features.agent.steps.rank import RankStep
from features.agent.steps.validate import ValidateStep
from features.agent.internal.run_state import RunState


class FakeLLM:
    """LLM gateway stub returning fixed plan/rank payloads (no network)."""

    async def plan(self, query: str) -> dict:
        return {
            "use_case": "gaming",
            "explanation": "Gaming needs a dedicated GPU.",
            "keywords": ["gaming laptop"],
            "requirements": {"min_ram_gb": 16, "gpu": "dedicated"},
            "max_price": 50000,
            "min_price": None,
        }

    async def rank(self, query: str, filters: dict, products: list[dict]) -> dict:
        return {"recommendations": [
            {"id": "2", "score": 90, "reason": "RTX 4050 within budget."},
            {"id": "1", "score": 80, "reason": "Cheaper RTX 3050."},
        ]}

    async def replan(self, query: str, filters: dict, passed: int, total: int) -> dict:
        return await FakeLLM.plan(self, query)


async def _no_progress(message: str) -> None:
    """No-op progress emitter for tests that call a step directly."""


def _dossier() -> ContextDossier:
    return ContextDossier(run_id=uuid4(), session_id=uuid4(),
                          user_query="gaming laptop under 50000 TL")


def _orchestrator() -> Orchestrator:
    steps = [PlanStep(), CollectStep(), ValidateStep(), RankStep()]
    toolbox = StepContext(llm=FakeLLM(), dataset=FakeDataset())
    return Orchestrator(steps, toolbox, repository=None)


def test_orchestrator_runs_to_done_with_recommendations():
    dossier = _dossier()

    final = asyncio.run(_orchestrator().run(dossier))

    assert final == Step.DONE
    recs = dossier.state.recommendations
    assert [r["product_id"] for r in recs] == ["2", "1"]
    assert recs[0]["rank"] == 1


def test_resume_continues_from_snapshot_step():
    dossier = _dossier()
    dossier.state = RunState(
        current_step=Step.VALIDATE,
        filters={"use_case": "gaming",
                 "requirements": {"min_ram_gb": 16, "gpu": "dedicated"},
                 "max_price": 50000},
        product_ids=["1", "2", "3", "4", "5", "6"],
    )

    final = asyncio.run(_orchestrator().run(dossier))

    started = [e["step"] for e in dossier.events if e["kind"] == "step_started"]
    assert final == Step.DONE
    assert started == ["validate", "rank"]


class FailingLLM(FakeLLM):
    async def plan(self, query: str) -> dict:
        raise RuntimeError("llm down")


class FakeRepository:
    """Records the save_checkpoint calls."""

    def __init__(self):
        self.checkpoints: list[dict] = []

    async def save_checkpoint(self, dossier, *, current_step=None, status=None,
                              last_error=None, finished=False):
        self.checkpoints.append({
            "events": [e["kind"] for e in dossier.events[dossier.saved:]],
            "current_step": current_step, "status": status, "last_error": last_error,
            "snapshot_step": dossier.state.current_step,
        })
        dossier.saved = len(dossier.events)

    async def save_recommendations(self, run_id, recs):
        pass


def _orchestrator_with(repo, llm) -> Orchestrator:
    steps = [PlanStep(), CollectStep(), ValidateStep(), RankStep()]
    return Orchestrator(steps, StepContext(llm=llm, dataset=FakeDataset()), repository=repo)


def test_failure_keeps_current_step_and_sets_status():
    repo = FakeRepository()
    dossier = _dossier()

    final = asyncio.run(_orchestrator_with(repo, FailingLLM()).run(dossier))

    last = repo.checkpoints[-1]
    assert final == Step.FAILED
    assert last["status"].value == "failed"
    assert last["current_step"] is None
    assert last["snapshot_step"] == Step.PLAN
    assert last["events"] == ["error", "run_failed"]


def test_step_finish_advances_current_step_in_same_checkpoint():
    repo = FakeRepository()
    dossier = _dossier()

    asyncio.run(_orchestrator_with(repo, FakeLLM()).run(dossier))

    plan_done = next(c for c in repo.checkpoints if "step_finished" in c["events"])
    assert plan_done["current_step"] == "collect"


def test_after_step_callback_runs_once_per_finished_step():
    calls = []

    async def renew():
        calls.append(1)
        return True

    asyncio.run(_orchestrator().run(_dossier(), after_step=renew))

    assert len(calls) == 4  # plan, collect, validate, rank


class LoopingValidateStep(ValidateStep):
    """Runs the real VALIDATE but always asks to go back to PLAN."""

    async def run(self, context_dossier, ctx, progress):
        result = await super().run(context_dossier, ctx, progress)
        result.next = Step.PLAN
        return result


def _looping_orchestrator() -> Orchestrator:
    steps = [PlanStep(), CollectStep(), LoopingValidateStep(), RankStep()]
    return Orchestrator(steps, StepContext(llm=FakeLLM(), dataset=FakeDataset()), repository=None)


def test_replan_limit_stops_the_loop_and_goes_to_rank():
    dossier = _dossier()

    final = asyncio.run(_looping_orchestrator().run(dossier))

    plans = [e for e in dossier.events if e["kind"] == "step_started" and e["step"] == "plan"]
    assert final == Step.DONE
    assert len(plans) == 3  # first plan + 2 re-plans
    assert dossier.state.replan_count == 2
    assert dossier.state.round == 3
    assert any(e["kind"] == "limit_reached" for e in dossier.events)
    assert dossier.state.recommendations  # RANK ran with the products it had


def test_cost_cap_blocks_replanning_at_once():
    dossier = _dossier()
    dossier.state.cost_usd = 1.0

    final = asyncio.run(_looping_orchestrator().run(dossier))

    plans = [e for e in dossier.events if e["kind"] == "step_started" and e["step"] == "plan"]
    assert final == Step.DONE
    assert len(plans) == 1
    assert dossier.state.replan_count == 0


class StrictThenLooseLLM(FakeLLM):
    """The first plan is too strict (no product passes), the re-plan is looser."""

    def __init__(self):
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
    dossier = _dossier()
    steps = [PlanStep(), CollectStep(), ValidateStep(), RankStep()]
    orchestrator = Orchestrator(steps, StepContext(llm=llm, dataset=FakeDataset()), repository=None)

    final = asyncio.run(orchestrator.run(dossier))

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
    dossier = _dossier()
    dossier.state = RunState(
        current_step=Step.VALIDATE,
        filters={"use_case": "gaming",
                 "requirements": {"min_ram_gb": min_ram, "gpu": "dedicated"},
                 "max_price": 50000},
        product_ids=["1", "2", "3", "4", "5", "6"],
    )
    return dossier


def test_validate_asks_for_replan_when_fewer_than_two_products_pass():
    ctx = StepContext(llm=FakeLLM(), dataset=FakeDataset())

    result = asyncio.run(ValidateStep().run(_validate_dossier(min_ram=32), ctx, _no_progress))

    assert result.next == Step.PLAN


def test_validate_goes_on_to_rank_when_two_products_pass():
    ctx = StepContext(llm=FakeLLM(), dataset=FakeDataset())

    result = asyncio.run(ValidateStep().run(_validate_dossier(min_ram=16), ctx, _no_progress))

    assert result.next is None


def test_missing_step_fails_the_run_with_a_clear_error():
    repo = FakeRepository()
    steps = [PlanStep(), CollectStep(), ValidateStep()]  # no RANK
    orchestrator = Orchestrator(steps, StepContext(llm=FakeLLM(), dataset=FakeDataset()),
                                repository=repo)

    final = asyncio.run(orchestrator.run(_dossier()))

    last = repo.checkpoints[-1]
    assert final == Step.FAILED
    assert last["status"].value == "failed"
    assert last["last_error"] == "Step rank is not implemented"
    assert last["events"] == ["decision", "run_failed"]


def test_lost_lease_stops_the_run_without_failing_it():
    repo = FakeRepository()
    dossier = _dossier()

    async def renew():
        return False  # another worker took the run over after PLAN

    final = asyncio.run(_orchestrator_with(repo, FakeLLM()).run(dossier, after_step=renew))

    assert final is None
    started = [e["step"] for e in dossier.events if e["kind"] == "step_started"]
    assert started == ["plan"]
    assert all(c["status"] is None or c["status"].value == "running" for c in repo.checkpoints)
    assert "run_failed" not in [e["kind"] for e in dossier.events]
    # nothing is left unsaved: the last checkpoint was the one before the lease check
    assert repo.checkpoints[-1]["events"] == ["step_finished"]
