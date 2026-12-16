import asyncio
from unittest.mock import AsyncMock, patch

import pytest
from openai import APIConnectionError, APITimeoutError

from adapters.llm.dtos.llm_request_dto import LLMRequestDto, Message
from adapters.llm.errors import (
    LLMConnectionError,
    LLMTimeoutError,
)
from adapters.llm.llm_adapter import LLMAdapter


def create_request():
    return LLMRequestDto(
        model="albot-cheap",
        messages=[Message(role="user", content="Merhaba!")],
    )


def test_timeout_error():
    async def scenario():
        adapter = LLMAdapter()

        try:
            with patch.object(
                adapter.client.chat.completions.with_raw_response,
                "create",
                new_callable=AsyncMock,
            ) as mock_create:
                mock_create.side_effect = APITimeoutError(request=None)

                with pytest.raises(LLMTimeoutError):
                    await adapter.generate(create_request())
        finally:
            await adapter.close()

    asyncio.run(scenario())


def test_connection_error():
    async def scenario():
        adapter = LLMAdapter()

        try:
            with patch.object(
                adapter.client.chat.completions.with_raw_response,
                "create",
                new_callable=AsyncMock,
            ) as mock_create:
                mock_create.side_effect = APIConnectionError(request=None)

                with pytest.raises(LLMConnectionError):
                    await adapter.generate(create_request())
        finally:
            await adapter.close()

    asyncio.run(scenario())
