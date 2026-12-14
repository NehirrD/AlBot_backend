import asyncio
import json
from uuid import uuid4

import pytest
from pydantic import BaseModel

from features.agent.dtos import SearchFilters
from features.agent.internal.context_dossier import ContextDossier
from features.agent.internal.fsm import Step
from features.agent.internal.gateways import ContextToolBox, FakeDataset
from features.agent.internal.llm_client import (
    LLMCallMetrics,
    LLMResult,
    LLMValidationError,
)
from features.agent.internal.prompts import PLAN_SYSTEM_PROMPT, RANK_SYSTEM_PROMPT
from features.agent.steps.plan import PlanStep
from features.agent.steps.rank import RankResponse, RankStep


class FakeLLMClient:
    def __init__(self, values):
        self.values = values
        self.requests = []

    async def ask_json(self, model, system, user, schema):
        self.requests.append(
            {"model": model, "system": system, "user": user, "schema": schema}
        )
        value = self.values[schema]
        return LLMResult(
            value=value,
            calls=[LLMCallMetrics(model, 12, 6, 34, None)],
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
    context = ContextToolBox(llm=llm, dataset=FakeDataset())
    dossier = ContextDossier(uuid4(), uuid4(), "Oyun laptopu arıyorum")

    result = asyncio.run(PlanStep().run(dossier, context))

    request = llm.requests[0]
    assert request["model"] == "albot-cheap"
    assert request["system"] == PLAN_SYSTEM_PROMPT
    assert request["user"] == dossier.user_query
    assert request["schema"] is SearchFilters
    assert result.data == {"filters": filters.model_dump(mode="json")}
    assert result.llm_calls == [LLMCallMetrics("albot-cheap", 12, 6, 34, None)]


def _rank_dossier(products):
    dossier = ContextDossier(uuid4(), uuid4(), "Gaming laptop")
    dossier.add(
        "step_finished",
        "orchestrator",
        Step.PLAN,
        data={"filters": {"requirements": {"min_ram_gb": 16}}},
    )
    dossier.add(
        "step_finished", "orchestrator", Step.VALIDATE, data={"products": products}
    )
    return dossier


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
    result = asyncio.run(
        RankStep().run(_rank_dossier(products), ContextToolBox(llm, FakeDataset()))
    )

    request = llm.requests[0]
    payload = json.loads(request["user"])
    assert request["model"] == "albot-strong"
    assert request["system"] == RANK_SYSTEM_PROMPT
    assert request["schema"] is RankResponse
    assert payload["user_request"] == "Gaming laptop"
    assert payload["requirements"] == {"min_ram_gb": 16}
    assert payload["candidates"] == products
    assert result.data == {
        "recommendations": [
            {
                "rank": 1,
                "product": products[0],
                "score": 92.0,
                "reason": "Daha uygun özellikler.",
            }
        ]
    }
    assert result.llm_calls == [LLMCallMetrics("albot-strong", 12, 6, 34, None)]


def test_rank_validation_failure_keeps_fallback_and_call_telemetry():
    products = [
        {"id": "p1", "title": "Laptop 1", "price": 1000, "ram_gb": 8, "gpu": "RTX"},
        {"id": "p2", "title": "Laptop 2", "price": 900, "ram_gb": 32, "gpu": "RTX"},
    ]
    calls = [LLMCallMetrics("albot-strong", 20, 10, 45, None)]

    class FailingLLMClient:
        async def ask_json(self, model, system, user, schema):
            assert schema is RankResponse
            raise LLMValidationError("invalid rank response", calls)

    result = asyncio.run(
        RankStep().run(
            _rank_dossier(products),
            ContextToolBox(FailingLLMClient(), FakeDataset()),
        )
    )

    recs = result.data["recommendations"]
    assert [rec["product"]["id"] for rec in recs] == ["p2", "p1"]
    assert result.llm_calls == calls
    assert "fallback used" in result.summary


def test_rank_response_schema_is_a_pydantic_model():
    assert issubclass(RankResponse, BaseModel)
