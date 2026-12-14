import asyncio
from uuid import uuid4

from features.agent.dtos import SearchFilters
from features.agent.internal.context_dossier import ContextDossier
from features.agent.internal.fsm import Step
from features.agent.internal.gateways import ContextToolBox, FakeDataset
from features.agent.internal.llm_client import LLMCallMetrics, LLMResult
from features.agent.internal.orchestrator import Orchestrator
from features.agent.steps.collect import CollectStep
from features.agent.steps.plan import PlanStep
from features.agent.steps.rank import RankStep
from features.agent.steps.validate import ValidateStep
from features.agent.steps.rank import RankResponse


class FakeLLM:
    """LLM client stub returning fixed Pydantic responses (no network)."""

    async def ask_json(self, model, system, user, schema):
        if schema is SearchFilters:
            value = schema.model_validate({
                "use_case": "gaming",
                "explanation": "Gaming needs a dedicated GPU.",
                "keywords": ["gaming laptop"],
                "requirements": {"min_ram_gb": 16, "gpu": "dedicated"},
                "max_price": 50000,
                "min_price": None,
            })
        elif schema is RankResponse:
            value = schema.model_validate({"recommendations": [
                {"id": "2", "score": 90, "reason": "RTX 4050 within budget."},
                {"id": "1", "score": 80, "reason": "Cheaper RTX 3050."},
            ]})
        else:
            raise AssertionError(f"Unexpected schema: {schema}")
        return LLMResult(value, [LLMCallMetrics(model, 12, 6, 34, None)])


def _dossier() -> ContextDossier:
    return ContextDossier(job_id=uuid4(), session_id=uuid4(),
                          user_query="gaming laptop under 50000 TL")


def _orchestrator() -> Orchestrator:
    steps = [PlanStep(), CollectStep(), ValidateStep(), RankStep()]
    toolbox = ContextToolBox(llm=FakeLLM(), dataset=FakeDataset())
    return Orchestrator(steps, toolbox, repository=None)


def test_orchestrator_runs_to_done_with_recommendations():
    dossier = _dossier()

    final = asyncio.run(_orchestrator().run(dossier))

    assert final == Step.DONE
    recs = dossier.get(Step.RANK)["recommendations"]
    assert [r["product"]["id"] for r in recs] == ["2", "1"]
    assert recs[0]["rank"] == 1


def test_orchestrator_journals_each_llm_call_without_changing_step_data():
    dossier = _dossier()

    asyncio.run(_orchestrator().run(dossier))

    call_events = [event for event in dossier.events if event["kind"] == "llm_call"]
    assert [event["actor"] for event in call_events] == ["llm_cheap", "llm_strong"]
    assert call_events[0]["data"] == {
        "model": "albot-cheap",
        "prompt_tokens": 12,
        "completion_tokens": 6,
        "duration_ms": 34,
        "cost_usd": None,
    }
    assert dossier.get(Step.PLAN).keys() == {"filters"}
    assert dossier.get(Step.RANK).keys() == {"recommendations"}


def test_resume_step_returns_unfinished_validate():
    dossier = _dossier()
    dossier.add("user_message", "user", summary=dossier.user_query)
    dossier.add("step_started", "orchestrator", Step.PLAN)
    dossier.add("step_finished", "orchestrator", Step.PLAN)
    dossier.add("step_started", "orchestrator", Step.COLLECT)
    dossier.add("step_finished", "orchestrator", Step.COLLECT)
    dossier.add("step_started", "orchestrator", Step.VALIDATE)

    assert dossier.resume_step() == Step.VALIDATE
