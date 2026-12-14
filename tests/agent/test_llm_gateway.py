import asyncio
import json
from unittest.mock import patch

import pytest

from adapters.llm.dtos.llm_response_dto import LLMResponseDto
from features.agent.internal.gateways import RealLLM


class FakeLLMAdapter:
    def __init__(self, responses):
        self.responses = responses
        self.requests = []

    async def generate(self, request):
        self.requests.append(request)
        return LLMResponseDto(
            content=self.responses.pop(0),
            model="test-model",
        )


def test_plan_uses_cheap_model_and_json_mode():
    async def scenario():
        adapter = FakeLLMAdapter(['{"requirements": {}}'])
        llm = RealLLM(adapter)

        result = await llm.plan("Oyun için laptop arıyorum.")

        request = adapter.requests[0]

        assert request.model == "albot-cheap"
        assert request.response_format == {"type": "json_object"}
        assert request.max_tokens == 4096
        assert request.temperature == 0.2
        assert result == {"requirements": {}}

    asyncio.run(scenario())


def test_rank_uses_strong_model_and_json_mode():
    async def scenario():
        adapter = FakeLLMAdapter(['{"recommendations": []}'])
        llm = RealLLM(adapter)

        result = await llm.rank(
            "Oyun için laptop arıyorum.",
            {"requirements": {"min_ram_gb": 16}},
            [{"id": "1", "price": 40000}],
        )

        request = adapter.requests[0]
        payload = json.loads(request.messages[1].content)

        assert request.model == "albot-strong"
        assert request.response_format == {"type": "json_object"}
        assert request.max_tokens == 4096
        assert payload["user_request"] == "Oyun için laptop arıyorum."
        assert payload["requirements"]["min_ram_gb"] == 16
        assert result == {"recommendations": []}

    asyncio.run(scenario())


def test_json_parser_rejects_extra_text():
    with pytest.raises(ValueError):
        RealLLM._parse_json('Cevap: {"success": true}')


def test_json_parser_rejects_non_object():
    with pytest.raises(ValueError):
        RealLLM._parse_json('["item1", "item2"]')


def test_invalid_json_is_retried():
    async def scenario():
        adapter = FakeLLMAdapter(
            [
                "Bu geçerli JSON değil.",
                '{"success": true}',
            ]
        )

        llm = RealLLM(adapter)
        result = await llm.plan("Test isteği")

        assert result == {"success": True}
        assert len(adapter.requests) == 2

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "first_response",
    ["not JSON", '["valid", "but not an object"]', '"valid JSON string"'],
)
def test_invalid_or_non_object_json_is_retried(first_response):
    async def scenario():
        adapter = FakeLLMAdapter([first_response, '{"success": true}'])
        llm = RealLLM(adapter)

        result = await llm.plan("Test isteği")

        assert result == {"success": True}
        assert len(adapter.requests) == 2

    asyncio.run(scenario())


def test_two_invalid_json_attempts_keep_existing_failure_behavior():
    async def scenario():
        adapter = FakeLLMAdapter(["not JSON", '["not", "an object"]'])
        llm = RealLLM(adapter)

        with pytest.raises(ValueError, match=r"LLM geçerli JSON döndürmedi \(2 deneme\)"):
            await llm.plan("Test isteği")

        assert len(adapter.requests) == 2

    asyncio.run(scenario())


def test_unrelated_parser_error_is_not_retried():
    async def scenario():
        adapter = FakeLLMAdapter(['{"success": true}'])
        llm = RealLLM(adapter)

        with patch.object(RealLLM, "_parse_json", side_effect=RuntimeError("bug")):
            with pytest.raises(RuntimeError, match="bug"):
                await llm.plan("Test isteği")

        assert len(adapter.requests) == 1

    asyncio.run(scenario())
