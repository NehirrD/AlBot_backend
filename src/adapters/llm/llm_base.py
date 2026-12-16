from abc import ABC, abstractmethod

from adapters.llm.dtos.llm_request_dto import LLMRequestDto
from adapters.llm.dtos.llm_response_dto import LLMResponseDto


class BaseLLMAdapter(ABC):
    """Base interface for AlBot LLM clients."""

    @abstractmethod
    async def generate(self, request: LLMRequestDto) -> LLMResponseDto:
        """Generates a response through the configured LLM gateway."""

    @abstractmethod
    async def close(self) -> None:
        """Closes the underlying client connection."""
