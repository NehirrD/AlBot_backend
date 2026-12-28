import asyncio
from unittest.mock import patch

import pytest
from pydantic import BaseModel

from adapters.llm.dtos.llm_response_dto import LLMResponseDto
from adapters.llm.errors import LLMTimeoutError
from features.agent.internal.llm_client import LLMCallFailed, LLMClient, LLMValidationError


class FakeLLMAdapter:
    def __init__(self, response):
        self.responses = response if isinstance(response, list) else [response]
        self.requests = []

    async def generate(self, request):
        self.requests.append(request)
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


def test_ask_text_returns_content_and_metrics():
    async def scenario():
        adapter = FakeLLMAdapter(
            LLMResponseDto(
                content="Size uygun laptopları araştırıyorum.",
                model="test-model",
                prompt_tokens=120,
                completion_tokens=35,
                reasoning_tokens=9,
                total_tokens=155,
                cost_usd=0.0021,
            )
        )
        client = LLMClient(adapter)

        with patch(
            "features.agent.internal.llm_client.perf_counter",
            side_effect=[10.0, 10.125],
        ):
            result = await client.ask_text(
                model="albot-cheap",
                system="You are a helpful assistant.",
                user="Oyun için laptop arıyorum.",
            )

        request = adapter.requests[0]
        metrics = result.calls[0]

        assert result.value == "Size uygun laptopları araştırıyorum."
        assert len(result.calls) == 1

        assert request.model == "albot-cheap"
        assert request.temperature == 0.7
        assert request.max_tokens == 4096
        assert request.messages[0].role == "system"
        assert request.messages[0].content == "You are a helpful assistant."
        assert request.messages[1].role == "user"
        assert request.messages[1].content == "Oyun için laptop arıyorum."

        assert metrics.alias == "albot-cheap"
        assert metrics.model == "test-model"  # the model that answered, not the alias
        assert metrics.prompt_tokens == 120
        assert metrics.completion_tokens == 35
        assert metrics.reasoning_tokens == 9
        assert metrics.duration_ms == 125
        assert metrics.cost_usd == 0.0021

    asyncio.run(scenario())


def test_ask_text_handles_missing_token_usage():
    async def scenario():
        adapter = FakeLLMAdapter(
            LLMResponseDto(
                content="Merhaba!",
                model="test-model",
            )
        )
        client = LLMClient(adapter)

        result = await client.ask_text(
            model="albot-strong",
            system="You are a helpful assistant.",
            user="Merhaba.",
        )

        metrics = result.calls[0]

        assert result.value == "Merhaba!"
        assert metrics.alias == "albot-strong"
        assert metrics.model == "test-model"
        assert metrics.prompt_tokens is None
        assert metrics.completion_tokens is None
        assert metrics.reasoning_tokens is None
        assert metrics.cost_usd is None
        assert metrics.duration_ms >= 0

    asyncio.run(scenario())


def test_client_can_be_created():
    client = LLMClient(FakeLLMAdapter(LLMResponseDto(content="ok", model="test-model")))

    assert isinstance(client, LLMClient)


def test_ask_json_validates_response_and_uses_json_mode():
    class ExampleSchema(BaseModel):
        answer: str

    async def scenario():
        adapter = FakeLLMAdapter(
            LLMResponseDto(
                content='{"answer":"ok"}',
                model="albot-strong",
                prompt_tokens=10,
                completion_tokens=4,
            )
        )
        client = LLMClient(adapter)
        result = await client.ask_json(
            model="albot-strong",
            system="JSON only",
            user="Return an answer",
            schema=ExampleSchema,
        )

        request = adapter.requests[0]
        assert request.model == "albot-strong"
        assert request.response_format == {"type": "json_object"}
        assert request.temperature == 0.2
        assert request.messages[0].content == "JSON only"
        assert request.messages[1].content == "Return an answer"
        assert result.value == ExampleSchema(answer="ok")
        assert result.calls[0].prompt_tokens == 10
        assert result.calls[0].model == "albot-strong"

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("first_content", "expected_error"),
    [
        ("not JSON", "json_invalid"),
        ('{"answer": 123}', "string_type"),
    ],
)
def test_ask_json_retries_validation_errors_and_preserves_each_call(first_content, expected_error):
    class ExampleSchema(BaseModel):
        answer: str

    async def scenario():
        adapter = FakeLLMAdapter(
            [
                LLMResponseDto(
                    content=first_content,
                    model="first-response-model",
                    prompt_tokens=11,
                    completion_tokens=7,
                ),
                LLMResponseDto(
                    content='{"answer":"fixed"}',
                    model="second-response-model",
                    prompt_tokens=19,
                    completion_tokens=5,
                ),
            ]
        )
        client = LLMClient(adapter)

        with patch(
            "features.agent.internal.llm_client.perf_counter",
            side_effect=[1.0, 1.010, 2.0, 2.025],
        ):
            result = await client.ask_json(
                "albot-cheap", "Keep this system prompt", "Original request", ExampleSchema
            )

        assert result.value == ExampleSchema(answer="fixed")
        assert len(adapter.requests) == 2
        assert [request.model for request in adapter.requests] == [
            "albot-cheap",
            "albot-cheap",
        ]
        assert all(
            request.response_format == {"type": "json_object"} for request in adapter.requests
        )
        assert all(
            request.messages[0].content == "Keep this system prompt" for request in adapter.requests
        )
        assert adapter.requests[0].messages[1].content == "Original request"
        retry_user = adapter.requests[1].messages[1].content
        assert "Original request" in retry_user
        assert expected_error in retry_user
        assert "Please return corrected JSON." in retry_user

        assert len(result.calls) == 2
        assert [call.alias for call in result.calls] == ["albot-cheap", "albot-cheap"]
        assert [call.model for call in result.calls] == [
            "first-response-model",
            "second-response-model",
        ]
        assert [call.prompt_tokens for call in result.calls] == [11, 19]
        assert [call.completion_tokens for call in result.calls] == [7, 5]
        assert [call.duration_ms for call in result.calls] == [10, 25]
        assert all(call.cost_usd is None for call in result.calls)

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("content", "expected_answer"),
    [
        pytest.param('```json\n{"answer":"ok"}\n```', "ok", id="json-fence"),
        pytest.param('\n```\n{"answer":"ok"}\n```\n', "ok", id="bare-fence"),
        pytest.param('{"answer":"ok"}', "ok", id="plain-json"),
        pytest.param(
            '{"answer":"use ```json {} ``` here"}',
            "use ```json {} ``` here",
            id="backticks-in-string",
        ),
        pytest.param(
            '```json\n{"answer":"use ```x``` here"}\n```',
            "use ```x``` here",
            id="fence-around-backticks-in-string",
        ),
    ],
)
def test_ask_json_strips_only_a_fence_wrapping_the_whole_response(content, expected_answer):
    class ExampleSchema(BaseModel):
        answer: str

    async def scenario():
        adapter = FakeLLMAdapter(LLMResponseDto(content=content, model="m"))
        result = await LLMClient(adapter).ask_json("albot-cheap", "system", "user", ExampleSchema)

        assert result.value == ExampleSchema(answer=expected_answer)
        assert len(result.calls) == 1

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "content",
    [
        pytest.param("```json\nnot JSON\n```", id="invalid-content-in-fence"),
        pytest.param('Here you go:\n```json\n{"answer":"ok"}\n```', id="text-around-fence"),
    ],
)
def test_ask_json_still_retries_and_fails_when_stripping_does_not_yield_json(content):
    class ExampleSchema(BaseModel):
        answer: str

    async def scenario():
        response = LLMResponseDto(content=content, model="m")
        adapter = FakeLLMAdapter([response, response])

        with pytest.raises(LLMValidationError, match="after 2 attempts") as raised:
            await LLMClient(adapter).ask_json("albot-cheap", "system", "user", ExampleSchema)

        assert "json_invalid" in adapter.requests[1].messages[1].content
        assert len(raised.value.calls) == 2

    asyncio.run(scenario())


def test_ask_json_raises_with_both_attempts_telemetry_after_two_invalid_responses():
    class ExampleSchema(BaseModel):
        answer: str

    async def scenario():
        adapter = FakeLLMAdapter(
            [
                LLMResponseDto(content="bad first", model="m1", prompt_tokens=3),
                LLMResponseDto(content='{"wrong":"field"}', model="m2", prompt_tokens=4),
            ]
        )
        client = LLMClient(adapter)

        with patch(
            "features.agent.internal.llm_client.perf_counter",
            side_effect=[1.0, 1.005, 2.0, 2.008],
        ):
            with pytest.raises(LLMValidationError, match="after 2 attempts") as raised:
                await client.ask_json("albot-strong", "system prompt", "request", ExampleSchema)

        assert len(adapter.requests) == 2
        assert [request.model for request in adapter.requests] == [
            "albot-strong",
            "albot-strong",
        ]
        assert len(raised.value.calls) == 2
        assert isinstance(raised.value, LLMCallFailed)
        assert [call.model for call in raised.value.calls] == ["m1", "m2"]
        assert [call.prompt_tokens for call in raised.value.calls] == [3, 4]
        assert [call.duration_ms for call in raised.value.calls] == [5, 8]

    asyncio.run(scenario())


def test_ask_json_does_not_retry_adapter_timeout():
    class ExampleSchema(BaseModel):
        answer: str

    async def scenario():
        adapter = FakeLLMAdapter([LLMTimeoutError("adapter timeout")])
        client = LLMClient(adapter)

        with pytest.raises(LLMCallFailed, match="adapter timeout") as raised:
            await client.ask_json("albot-cheap", "system", "user", ExampleSchema)

        assert len(adapter.requests) == 1
        assert isinstance(raised.value.__cause__, LLMTimeoutError)

    asyncio.run(scenario())


def test_ask_json_keeps_validation_attempt_telemetry_if_next_adapter_call_fails():
    class ExampleSchema(BaseModel):
        answer: str

    async def scenario():
        adapter = FakeLLMAdapter(
            [
                LLMResponseDto(
                    content="invalid JSON",
                    model="ignored",
                    prompt_tokens=14,
                    completion_tokens=3,
                ),
                LLMTimeoutError("retry timed out"),
            ]
        )
        client = LLMClient(adapter)

        with patch(
            "features.agent.internal.llm_client.perf_counter",
            side_effect=[1.0, 1.020, 2.0, 2.030],
        ):
            with pytest.raises(LLMCallFailed, match="retry timed out") as raised:
                await client.ask_json("albot-strong", "system", "user", ExampleSchema)

        assert len(adapter.requests) == 2
        assert isinstance(raised.value.__cause__, LLMTimeoutError)
        assert [call.alias for call in raised.value.calls] == [
            "albot-strong",
            "albot-strong",
        ]
        assert [call.model for call in raised.value.calls] == ["ignored", None]
        assert [call.prompt_tokens for call in raised.value.calls] == [14, None]
        assert [call.completion_tokens for call in raised.value.calls] == [3, None]
        assert [call.duration_ms for call in raised.value.calls] == [20, 30]

    asyncio.run(scenario())


@pytest.mark.parametrize("method", ["ask_text", "ask_json"])
def test_unsupported_model_alias_is_rejected_before_adapter_call(method):
    class ExampleSchema(BaseModel):
        answer: str

    async def scenario():
        adapter = FakeLLMAdapter(LLMResponseDto(content="ok", model="test"))
        client = LLMClient(adapter)

        with pytest.raises(ValueError, match="Unsupported LLM model alias"):
            if method == "ask_text":
                await client.ask_text("unknown-model", "system", "user")
            else:
                await client.ask_json("unknown-model", "system", "user", ExampleSchema)

        assert adapter.requests == []

    asyncio.run(scenario())


def test_adapter_error_is_wrapped_in_llm_call_failed():
    async def scenario():
        error = LLMTimeoutError("adapter timeout")

        class FailingAdapter:
            async def generate(self, request):
                raise error

        client = LLMClient(FailingAdapter())
        with pytest.raises(LLMCallFailed) as raised:
            await client.ask_text("albot-cheap", "system", "user")

        assert raised.value.__cause__ is error
        [call] = raised.value.calls
        assert call.alias == "albot-cheap"
        assert call.model is None
        assert call.prompt_tokens is None

    asyncio.run(scenario())


def test_temperature_can_be_overridden():
    class ExampleSchema(BaseModel):
        answer: str

    async def scenario():
        adapter = FakeLLMAdapter(
            [
                LLMResponseDto(content="text", model="m"),
                LLMResponseDto(content='{"answer":"ok"}', model="m"),
            ]
        )
        client = LLMClient(adapter)

        await client.ask_text("albot-cheap", "system", "user", temperature=0.1)
        await client.ask_json("albot-strong", "system", "user", ExampleSchema, temperature=0.3)

        assert [request.temperature for request in adapter.requests] == [0.1, 0.3]

    asyncio.run(scenario())
