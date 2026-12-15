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
    assert started == ["validate", "rank"]  # plan ve collect tekrar çalışmadı
