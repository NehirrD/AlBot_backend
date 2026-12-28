import asyncio
import json
from uuid import uuid4

from pydantic import BaseModel

from features.agent.dtos import SearchFilters
from features.agent.internal.context_dossier import ContextDossier
from features.agent.internal.fsm import Step
from features.agent.internal.gateways import FakeDataset, StepContext
from features.agent.internal.llm_client import (
    LLMCallFailed,
    LLMCallMetrics,
    LLMResult,
    LLMValidationError,
)
from features.agent.internal.prompts import (
    PLAN_SYSTEM_PROMPT,
    RANK_SYSTEM_PROMPT,
    REPLAN_SYSTEM_PROMPT,
)
from features.agent.internal.run_state import RunState
from features.agent.steps.plan import PlanStep
from features.agent.steps.rank import RankResponse, RankStep
from features.chat.domain import trim_history


def _metrics(alias, prompt_tokens=12):
    return LLMCallMetrics(
        alias=alias,
        model=f"provider/{alias}",
        prompt_tokens=prompt_tokens,
        completion_tokens=6,
        duration_ms=34,
    )


async def _no_progress(message: str) -> None:
    pass


class FakeLLMClient:
    def __init__(self, values):
        self.values = values
        self.requests = []

    async def ask_json(self, model, system, user, schema, temperature=None):
        self.requests.append(
            {
                "model": model,
                "system": system,
                "user": user,
                "schema": schema,
                "temperature": temperature,
            }
        )
        value = self.values[schema]
        return LLMResult(
            value=value,
            calls=[_metrics(model)],
        )


def test_plan_step_calls_generic_client_and_preserves_output_shape():
    filters = SearchFilters(
        use_case="gaming",
        explanation="Oyun için özel GPU gerekir.",
        keywords=["gaming laptop"],
        requirements={"min_ram_gb": 16, "gpu": "dedicated"},
        max_price=50000,
    )
    llm = FakeLLMClient({SearchFilters: filters})
    context = StepContext(llm=llm, dataset=FakeDataset())
    dossier = ContextDossier(uuid4(), uuid4(), "Oyun laptopu arıyorum")

    result = asyncio.run(PlanStep().run(dossier, context, _no_progress))

    request = llm.requests[0]
    assert request["model"] == "albot-cheap"
    assert request["system"] == PLAN_SYSTEM_PROMPT
    assert request["user"] == dossier.user_query
    assert request["schema"] is SearchFilters
    assert request["temperature"] == 0.2
    assert result.data == {"filters": filters.model_dump(mode="json"), "replan": False}
    assert dossier.state.filters == filters.model_dump(mode="json")
    assert result.llm_calls == [_metrics("albot-cheap")]


def test_replan_goes_through_ask_json_with_previous_filters():
    loose = SearchFilters(
        use_case="gaming",
        explanation="RAM gereksinimini 16 GB'a indirdim.",
        requirements={"min_ram_gb": 16, "gpu": "dedicated"},
        max_price=50000,
    )
    llm = FakeLLMClient({SearchFilters: loose})
    dossier = ContextDossier(uuid4(), uuid4(), "Oyun laptopu")
    strict = {"requirements": {"min_ram_gb": 32, "gpu": "dedicated"}, "max_price": 50000}
    dossier.state = RunState(round=2, filters=strict, product_ids=["1", "2", "3"], valid_ids=["1"])

    result = asyncio.run(
        PlanStep().run(dossier, StepContext(llm=llm, dataset=FakeDataset()), _no_progress)
    )

    [request] = llm.requests
    assert request["model"] == "albot-cheap"
    assert request["system"] == REPLAN_SYSTEM_PROMPT
    assert request["schema"] is SearchFilters
    assert request["temperature"] == 0.2
    assert json.loads(request["user"]) == {
        "user_request": "Oyun laptopu",
        "previous_filters": strict,
        "result": {"passed": 1, "total": 3},
    }
    assert result.data["replan"] is True
    assert dossier.state.filters["requirements"]["min_ram_gb"] == 16
    assert result.llm_calls == [_metrics("albot-cheap")]


def _rank_dossier(products):
    dossier = ContextDossier(uuid4(), uuid4(), "Gaming laptop")
    dossier.state = RunState(
        current_step=Step.RANK,
        filters={"requirements": {"min_ram_gb": 16}},
        valid_ids=[str(p["id"]) for p in products],
    )
    return dossier


class ListDataset:
    def __init__(self, products):
        self.products = products

    async def all(self):
        return list(self.products)

    async def get_many(self, ids):
        return [p for p in self.products if str(p["id"]) in set(ids)]


def test_rank_step_uses_typed_response_and_preserves_recommendation_shape():
    products = [
        {"id": "p1", "title": "Laptop 1", "price": 1000, "ram_gb": 16, "gpu": "RTX"},
        {"id": "p2", "title": "Laptop 2", "price": 900, "ram_gb": 8, "gpu": "RTX"},
    ]
    response = RankResponse(
        recommendations=[
            {"id": "p1", "score": 92, "reason": "Daha uygun özellikler."},
            {"id": "unknown", "score": 100, "reason": "Geçersiz ürün."},
        ]
    )
    llm = FakeLLMClient({RankResponse: response})
    dossier = _rank_dossier(products)
    result = asyncio.run(
        RankStep().run(dossier, StepContext(llm, ListDataset(products)), _no_progress)
    )

    request = llm.requests[0]
    payload = json.loads(request["user"])
    assert request["model"] == "albot-strong"
    assert request["system"] == RANK_SYSTEM_PROMPT
    assert request["schema"] is RankResponse
    assert request["temperature"] == 0.3
    assert payload["user_request"] == "Gaming laptop"
    assert payload["requirements"] == {"min_ram_gb": 16}
    assert payload["candidates"] == products
    assert result.data == {"count": 1}
    assert dossier.state.recommendations == [
        {"rank": 1, "product_id": "p1", "score": 92.0, "reason": "Daha uygun özellikler."}
    ]
    assert result.llm_calls == [_metrics("albot-strong")]


def test_rank_validation_failure_keeps_fallback_and_call_telemetry():
    products = [
        {"id": "p1", "title": "Laptop 1", "price": 1000, "ram_gb": 8, "gpu": "RTX"},
        {"id": "p2", "title": "Laptop 2", "price": 900, "ram_gb": 32, "gpu": "RTX"},
    ]
    calls = [_metrics("albot-strong", prompt_tokens=20)]

    class FailingLLMClient:
        async def ask_json(self, model, system, user, schema, temperature=None):
            assert schema is RankResponse
            raise LLMValidationError("invalid rank response", calls)

    dossier = _rank_dossier(products)
    result = asyncio.run(
        RankStep().run(
            dossier,
            StepContext(FailingLLMClient(), ListDataset(products)),
            _no_progress,
        )
    )

    recs = dossier.state.recommendations
    assert [rec["product_id"] for rec in recs] == ["p2", "p1"]
    assert result.llm_calls == calls
    assert "fallback used" in result.summary


def test_rank_response_schema_is_a_pydantic_model():
    assert issubclass(RankResponse, BaseModel)


def test_rank_adapter_failure_keeps_fallback_and_failed_call_telemetry():
    products = [
        {"id": "p1", "title": "Laptop 1", "price": 1000, "ram_gb": 8, "gpu": "RTX"},
        {"id": "p2", "title": "Laptop 2", "price": 900, "ram_gb": 32, "gpu": "RTX"},
    ]
    calls = [
        LLMCallMetrics(
            alias="albot-strong",
            model=None,
            prompt_tokens=None,
            completion_tokens=None,
            duration_ms=60,
        )
    ]

    class TimingOutLLMClient:
        async def ask_json(self, model, system, user, schema, temperature=None):
            raise LLMCallFailed("LLM request failed (albot-strong): timeout", calls)

    dossier = _rank_dossier(products)
    result = asyncio.run(
        RankStep().run(
            dossier, StepContext(TimingOutLLMClient(), ListDataset(products)), _no_progress
        )
    )

    assert [rec["product_id"] for rec in dossier.state.recommendations] == ["p2", "p1"]
    assert result.llm_calls == calls
    assert "fallback used" in result.summary


def test_trim_history_keeps_the_newest_messages():
    old = {"role": "user", "text": "a" * 100}
    new = {"role": "user", "text": "b" * 100}

    # There is space for only one message.
    assert trim_history([old, new], max_chars=150) == [new]


def test_plan_sends_history_to_the_llm():
    history = [{"role": "user", "text": "oyun laptopu"}]
    llm = FakeLLMClient({SearchFilters: SearchFilters(use_case="gaming", explanation="ok")})
    dossier = ContextDossier(uuid4(), uuid4(), "daha ucuz olsun", history=history)

    asyncio.run(PlanStep().run(dossier, StepContext(llm=llm, dataset=FakeDataset()), _no_progress))

    sent = json.loads(llm.requests[0]["user"])
    assert sent == {"history": history, "user_request": "daha ucuz olsun"}
