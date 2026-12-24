import re
from dataclasses import dataclass
from time import perf_counter
from typing import Literal, TypeVar

from pydantic import BaseModel, ValidationError

from adapters.llm.dtos.llm_request_dto import LLMRequestDto, Message
from adapters.llm.dtos.llm_response_dto import LLMResponseDto
from adapters.llm.llm_base import BaseLLMAdapter

TModel = TypeVar("TModel", bound=BaseModel)
LLMModel = Literal["albot-cheap", "albot-strong"]

# Matches only when one markdown fence wraps the entire response.
_WRAPPING_FENCE = re.compile(r"\s*```(?:json)?(.*)```\s*", re.DOTALL | re.IGNORECASE)


@dataclass(frozen=True)
class LLMCallMetrics:
    """Telemetry information for one LLM request."""

    alias: str  # the alias we asked for (albot-cheap / albot-strong)
    model: str | None  # the model that actually answered; None if the request failed
    prompt_tokens: int | None
    completion_tokens: int | None
    duration_ms: int
    reasoning_tokens: int | None = None
    cost_usd: float | None = None  # None = the proxy did not report a cost


@dataclass
class LLMResult[T]:
    """LLM response together with its call metrics."""

    value: T
    calls: list[LLMCallMetrics]


class LLMCallFailed(Exception):
    """An LLM request failed. ``calls`` holds the metrics of every request made so far,
    so the orchestrator can still journal them. The original error is ``__cause__``.
    """

    def __init__(self, message: str, calls: list[LLMCallMetrics]):
        super().__init__(message)
        self.calls = calls


class LLMValidationError(LLMCallFailed, ValueError):
    """Raised when JSON validation fails on both allowed attempts."""


class LLMClient:
    """Generic client for communicating with LLM models."""

    MAX_TOKENS = 4096
    TEXT_TEMPERATURE = 0.7
    JSON_TEMPERATURE = 0.2
    MAX_JSON_ATTEMPTS = 2

    def __init__(self, adapter: BaseLLMAdapter):
        self.adapter = adapter

    @staticmethod
    def _validate_model(model: LLMModel) -> None:
        if model not in ("albot-cheap", "albot-strong"):
            raise ValueError(f"Unsupported LLM model alias: {model}")

    async def _generate(
        self, request: LLMRequestDto, alias: str, calls: list[LLMCallMetrics]
    ) -> LLMResponseDto:
        """Sends one request and appends its metrics to ``calls``.
        An adapter error becomes LLMCallFailed (raised from the original error).
        """
        start_time = perf_counter()
        try:
            response = await self.adapter.generate(request)
        except Exception as error:
            duration_ms = round((perf_counter() - start_time) * 1000)
            calls.append(
                LLMCallMetrics(
                    alias=alias,
                    model=None,
                    prompt_tokens=None,
                    completion_tokens=None,
                    duration_ms=duration_ms,
                )
            )
            raise LLMCallFailed(f"LLM request failed ({alias}): {error}", calls) from error
        duration_ms = round((perf_counter() - start_time) * 1000)
        calls.append(
            LLMCallMetrics(
                alias=alias,
                model=response.model,
                prompt_tokens=response.prompt_tokens,
                completion_tokens=response.completion_tokens,
                reasoning_tokens=response.reasoning_tokens,
                duration_ms=duration_ms,
                cost_usd=response.cost_usd,
            )
        )
        return response

    @classmethod
    def _request(
        cls,
        model: str,
        system: str,
        user: str,
        temperature: float,
        response_format: dict | None = None,
    ) -> LLMRequestDto:
        return LLMRequestDto(
            model=model,
            messages=[
                Message(role="system", content=system),
                Message(role="user", content=user),
            ],
            temperature=temperature,
            max_tokens=cls.MAX_TOKENS,
            response_format=response_format,
        )

    @staticmethod
    def _strip_code_fence(content: str) -> str:
        """Some models wrap their JSON in ```json ... ``` even in JSON mode."""
        match = _WRAPPING_FENCE.fullmatch(content)
        return match.group(1) if match else content

    async def ask_text(
        self,
        model: LLMModel,
        system: str,
        user: str,
        temperature: float = TEXT_TEMPERATURE,
    ) -> LLMResult[str]:
        self._validate_model(model)
        calls: list[LLMCallMetrics] = []
        response = await self._generate(
            self._request(model, system, user, temperature), model, calls
        )
        return LLMResult(value=response.content, calls=calls)

    async def ask_json(
        self,
        model: LLMModel,
        system: str,
        user: str,
        schema: type[TModel],
        temperature: float = JSON_TEMPERATURE,
    ) -> LLMResult[TModel]:
        """Requests JSON, validates it, and retries once with validation feedback."""
        self._validate_model(model)
        calls: list[LLMCallMetrics] = []
        current_user = user
        last_error: ValidationError | None = None

        for attempt in range(self.MAX_JSON_ATTEMPTS):
            request = self._request(
                model, system, current_user, temperature, response_format={"type": "json_object"}
            )
            response = await self._generate(request, model, calls)
            try:
                value = schema.model_validate_json(self._strip_code_fence(response.content))
            except ValidationError as error:
                last_error = error
                if attempt == 0:
                    current_user = (
                        f"{user}\n\nYour previous response failed JSON/schema validation. "
                        f"Validation error: {error}\nPlease return corrected JSON."
                    )
                continue

            return LLMResult(value=value, calls=calls)

        raise LLMValidationError(
            f"LLM response failed JSON/schema validation after "
            f"{self.MAX_JSON_ATTEMPTS} attempts: {last_error}",
            calls=calls,
        ) from last_error
