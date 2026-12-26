import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from openai import AsyncOpenAI
from openai.types.chat import ChatCompletionMessageFunctionToolCall

from adapters.llm.dtos.llm_request_dto import LLMRequestDto, Message
from adapters.llm.errors import LLMResponseError
from adapters.llm.llm_adapter import LLMAdapter


def create_response(content=None, tool_calls=None, finish_reason="stop", headers=None):
    """Mimics the raw response of ``chat.completions.with_raw_response.create``."""
    completion = SimpleNamespace(
        choices=[
            SimpleNamespace(
                message=SimpleNamespace(
                    content=content,
                    tool_calls=tool_calls,
                ),
                finish_reason=finish_reason,
            )
        ],
        model="albot-cheap",
        usage=None,
    )
    return SimpleNamespace(parse=lambda: completion, headers=headers or {})


def test_default_max_tokens():
    request = LLMRequestDto(messages=[Message(role="user", content="Merhaba")])

    assert request.max_tokens == 4096


def test_tool_message_serialization():
    message = Message(
        role="tool",
        content='{"result": "success"}',
        tool_call_id="call_123",
    )

    assert message.model_dump(exclude_none=True) == {
        "role": "tool",
        "content": '{"result": "success"}',
        "tool_call_id": "call_123",
    }


def test_assistant_message_serializes_multiple_tool_calls():
    message = Message(
        role="assistant",
        tool_calls=[
            {
                "id": "call_1",
                "type": "function",
                "function": {"name": "search", "arguments": '{"q":"one"}'},
            },
            {
                "id": "call_2",
                "type": "function",
                "function": {"name": "lookup", "arguments": '{"id":"two"}'},
            },
        ],
    )

    assert message.model_dump(exclude_none=True) == {
        "role": "assistant",
        "tool_calls": [
            {
                "id": "call_1",
                "type": "function",
                "function": {"name": "search", "arguments": '{"q":"one"}'},
            },
            {
                "id": "call_2",
                "type": "function",
                "function": {"name": "lookup", "arguments": '{"id":"two"}'},
            },
        ],
    }


@pytest.mark.parametrize("tool_call_id", ["", "   "])
def test_tool_call_id_must_not_be_blank(tool_call_id):
    with pytest.raises(ValueError):
        Message(role="tool", content="result", tool_call_id=tool_call_id)


def test_successful_text_response():
    async def scenario():
        adapter = LLMAdapter()

        try:
            request = LLMRequestDto(
                model="albot-cheap",
                messages=[Message(role="user", content="Merhaba!")],
            )

            with patch.object(
                adapter.client.chat.completions.with_raw_response,
                "create",
                new_callable=AsyncMock,
                return_value=create_response("Merhaba!"),
            ) as mock_create:
                response = await adapter.generate(request)

                assert response.content == "Merhaba!"
                assert response.tool_calls is None
                assert response.model == "albot-cheap"

                mock_create.assert_awaited_once()
        finally:
            await adapter.close()

    asyncio.run(scenario())


def test_empty_content_with_tool_calls_is_valid():
    async def scenario():
        adapter = LLMAdapter()

        tool_call_data = {
            "id": "call_123",
            "type": "function",
            "function": {
                "name": "web_search",
                "arguments": '{"query": "Ankara hava durumu"}',
            },
        }

        tool_call = SimpleNamespace(model_dump=lambda mode="python": tool_call_data)

        try:
            request = LLMRequestDto(
                model="albot-strong",
                messages=[Message(role="user", content="Ankara hava durumu")],
                tools=[
                    {
                        "type": "function",
                        "function": {
                            "name": "web_search",
                            "description": "Search the web",
                            "parameters": {
                                "type": "object",
                                "properties": {"query": {"type": "string"}},
                                "required": ["query"],
                            },
                        },
                    }
                ],
                tool_choice="auto",
            )

            with patch.object(
                adapter.client.chat.completions.with_raw_response,
                "create",
                new_callable=AsyncMock,
                return_value=create_response(
                    content=None,
                    tool_calls=[tool_call],
                    finish_reason="tool_calls",
                ),
            ):
                response = await adapter.generate(request)

                assert response.content == ""
                assert response.tool_calls == [tool_call_data]
                assert response.finish_reason == "tool_calls"
        finally:
            await adapter.close()

    asyncio.run(scenario())


def test_sdk_tool_calls_are_preserved_with_multiple_calls_and_content():
    async def scenario():
        adapter = LLMAdapter()
        call_data = [
            {
                "id": "call_sdk_1",
                "type": "function",
                "function": {"name": "search", "arguments": '{"q":"Ankara"}'},
            },
            {
                "id": "call_sdk_2",
                "type": "function",
                "function": {"name": "weather", "arguments": '{"city":"Ankara"}'},
            },
        ]
        sdk_calls = [
            ChatCompletionMessageFunctionToolCall.model_validate(call) for call in call_data
        ]

        try:
            request = LLMRequestDto(
                model="albot-strong",
                messages=[Message(role="user", content="Ankara")],
            )
            with patch.object(
                adapter.client.chat.completions.with_raw_response,
                "create",
                new_callable=AsyncMock,
                return_value=create_response(
                    content="İşte sonuç.",
                    tool_calls=sdk_calls,
                    finish_reason="tool_calls",
                ),
            ):
                response = await adapter.generate(request)

            assert response.content == "İşte sonuç."
            assert response.tool_calls == call_data
        finally:
            await adapter.close()

    asyncio.run(scenario())


def test_tool_call_conversation_round_trip_with_mocked_async_openai():
    async def scenario():
        tool_call_data = [
            {
                "id": "call_search_1",
                "type": "function",
                "function": {"name": "web_search", "arguments": '{"q":"Ankara"}'},
            },
            {
                "id": "call_weather_2",
                "type": "function",
                "function": {"name": "get_weather", "arguments": '{"city":"Ankara"}'},
            },
        ]
        sdk_tool_calls = [
            ChatCompletionMessageFunctionToolCall.model_validate(call) for call in tool_call_data
        ]
        tool_definitions = [
            {
                "type": "function",
                "function": {
                    "name": "web_search",
                    "description": "Search the web",
                    "parameters": {"type": "object", "properties": {"q": {"type": "string"}}},
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "get_weather",
                    "description": "Get current weather",
                    "parameters": {"type": "object", "properties": {"city": {"type": "string"}}},
                },
            },
        ]

        with patch("adapters.llm.llm_adapter.AsyncOpenAI") as mock_openai:
            client = mock_openai.return_value
            create = AsyncMock(
                side_effect=[
                    create_response(
                        content=None,
                        tool_calls=sdk_tool_calls,
                        finish_reason="tool_calls",
                    ),
                    create_response(content="Ankara'da hava açık."),
                ]
            )
            client.chat.completions.with_raw_response.create = create
            client.close = AsyncMock()

            adapter = LLMAdapter()
            first_request = LLMRequestDto(
                model="albot-strong",
                messages=[Message(role="user", content="Ankara'da hava nasıl?")],
                tools=tool_definitions,
                tool_choice="auto",
                response_format={"type": "json_object"},
            )
            first_response = await adapter.generate(first_request)

            assert first_response.content == ""
            assert first_response.tool_calls == tool_call_data

            followup_request = LLMRequestDto(
                model="albot-strong",
                messages=[
                    Message(role="user", content="Ankara'da hava nasıl?"),
                    Message(
                        role="assistant",
                        content=first_response.content or None,
                        tool_calls=first_response.tool_calls,
                    ),
                    Message(
                        role="tool",
                        tool_call_id="call_search_1",
                        content='{"results": ["weather report"]}',
                    ),
                    Message(
                        role="tool",
                        tool_call_id="call_weather_2",
                        content='{"temperature_c": 18}',
                    ),
                ],
            )
            final_response = await adapter.generate(followup_request)
            await adapter.close()

            assert final_response.content == "Ankara'da hava açık."
            assert create.await_count == 2

            first_payload, followup_payload = [call.kwargs for call in create.await_args_list]
            assert first_payload["tools"] == tool_definitions
            assert first_payload["tool_choice"] == "auto"
            assert first_payload["response_format"] == {"type": "json_object"}
            assert first_payload["messages"] == [
                {"role": "user", "content": "Ankara'da hava nasıl?"}
            ]
            assert followup_payload["messages"] == [
                {"role": "user", "content": "Ankara'da hava nasıl?"},
                {"role": "assistant", "tool_calls": tool_call_data},
                {
                    "role": "tool",
                    "tool_call_id": "call_search_1",
                    "content": '{"results": ["weather report"]}',
                },
                {
                    "role": "tool",
                    "tool_call_id": "call_weather_2",
                    "content": '{"temperature_c": 18}',
                },
            ]

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("content", "tool_calls", "raises"),
    [
        (None, [], True),
        ("", [], True),
        ("   \n", [], True),
        (None, None, True),
        ("", None, True),
        ("  ", None, True),
        (None, [{"id": "call"}], False),
        ("", [{"id": "call"}], False),
        (" \n ", [{"id": "call"}], False),
        ("Metin yanıtı", [], False),
    ],
)
def test_content_and_tool_call_empty_boundaries(content, tool_calls, raises):
    async def scenario():
        adapter = LLMAdapter()

        try:
            request = LLMRequestDto(
                model="albot-cheap",
                messages=[Message(role="user", content="Merhaba")],
            )

            with patch.object(
                adapter.client.chat.completions.with_raw_response,
                "create",
                new_callable=AsyncMock,
                return_value=create_response(content=content, tool_calls=tool_calls),
            ):
                if raises:
                    with pytest.raises(LLMResponseError):
                        await adapter.generate(request)
                else:
                    response = await adapter.generate(request)
                    assert response.content == (content or "")
                    assert response.tool_calls == (tool_calls or None)
        finally:
            await adapter.close()

    asyncio.run(scenario())


def test_tools_and_json_mode_are_forwarded():
    async def scenario():
        adapter = LLMAdapter()

        tools = [
            {
                "type": "function",
                "function": {
                    "name": "web_search",
                    "description": "Search the web",
                    "parameters": {
                        "type": "object",
                        "properties": {"query": {"type": "string"}},
                    },
                },
            }
        ]

        response_format = {
            "type": "json_schema",
            "json_schema": {
                "name": "lookup_result",
                "strict": True,
                "schema": {
                    "type": "object",
                    "properties": {"success": {"type": "boolean"}},
                    "required": ["success"],
                    "additionalProperties": False,
                },
            },
        }

        try:
            request = LLMRequestDto(
                model="albot-cheap",
                messages=[
                    Message(
                        role="assistant",
                        tool_calls=[
                            {
                                "id": "call_123",
                                "type": "function",
                                "function": {
                                    "name": "web_search",
                                    "arguments": '{"query": "Ankara"}',
                                },
                            }
                        ],
                    ),
                    Message(
                        role="tool",
                        content='{"results": []}',
                        tool_call_id="call_123",
                    ),
                ],
                tools=tools,
                tool_choice="auto",
                response_format=response_format,
            )

            with patch.object(
                adapter.client.chat.completions.with_raw_response,
                "create",
                new_callable=AsyncMock,
                return_value=create_response('{"success": true}'),
            ) as mock_create:
                response = await adapter.generate(request)

                params = mock_create.await_args.kwargs

                assert params["tools"] == tools
                assert params["tool_choice"] == "auto"
                assert params["response_format"] == response_format
                assert params["max_tokens"] == 4096

                assert params["messages"][0]["tool_calls"]
                assert params["messages"][1]["role"] == "tool"
                assert params["messages"][1]["tool_call_id"] == "call_123"

                assert response.content == '{"success": true}'
        finally:
            await adapter.close()

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("headers", "expected"),
    [
        ({"x-litellm-response-cost": "0.000123"}, 0.000123),
        ({"x-litellm-response-cost": "not-a-number"}, None),
        ({"x-litellm-response-cost": "-1"}, None),
        ({}, None),
    ],
)
def test_cost_comes_from_litellm_response_header(headers, expected):
    async def scenario():
        adapter = LLMAdapter()

        try:
            with patch.object(
                adapter.client.chat.completions.with_raw_response,
                "create",
                new_callable=AsyncMock,
                return_value=create_response("ok", headers=headers),
            ):
                response = await adapter.generate(
                    LLMRequestDto(
                        model="albot-cheap",
                        messages=[Message(role="user", content="Merhaba!")],
                    )
                )

            assert response.cost_usd == expected
        finally:
            await adapter.close()

    asyncio.run(scenario())


def test_real_sdk_response_maps_model_reasoning_tokens_and_cost():
    """Runs the real OpenAI SDK against a mocked HTTP transport (no network)."""

    def handler(request: httpx.Request) -> httpx.Response:
        body = {
            "id": "chatcmpl-1",
            "object": "chat.completion",
            "created": 1,
            "model": "cloudflare/@cf/openai/gpt-oss-120b",
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": "ok"},
                    "finish_reason": "stop",
                }
            ],
            "usage": {
                "prompt_tokens": 30,
                "completion_tokens": 12,
                "total_tokens": 42,
                "completion_tokens_details": {"reasoning_tokens": 7},
            },
        }
        return httpx.Response(200, json=body, headers={"x-litellm-response-cost": "0.00042"})

    async def scenario():
        adapter = LLMAdapter()
        await adapter.close()
        adapter.client = AsyncOpenAI(
            base_url="http://litellm.test/v1",
            api_key="test-key",
            http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
        )
        try:
            response = await adapter.generate(
                LLMRequestDto(
                    model="albot-strong",
                    messages=[Message(role="user", content="Merhaba!")],
                )
            )
        finally:
            await adapter.close()

        assert response.content == "ok"
        assert response.model == "cloudflare/@cf/openai/gpt-oss-120b"
        assert response.reasoning_tokens == 7
        assert response.cost_usd == 0.00042

    asyncio.run(scenario())
