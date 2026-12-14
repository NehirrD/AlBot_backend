from dataclasses import dataclass
from time import perf_counter
from typing import Generic, Literal, TypeVar

from adapters.llm.dtos.llm_request_dto import LLMRequestDto, Message
from adapters.llm.llm_base import BaseLLMAdapter
from pydantic import BaseModel, ValidationError

T = TypeVar("T")
TModel = TypeVar("TModel", bound=BaseModel)
LLMModel = Literal["albot-cheap", "albot-strong"]


@dataclass(frozen=True)
class LLMCallMetrics:
    """Telemetry information for one LLM request."""

    model: str
    prompt_tokens: int | None
    completion_tokens: int | None
    duration_ms: int
    cost_usd: float | None = None


@dataclass
class LLMResult(Generic[T]):
    """LLM response together with its call metrics."""

    value: T
    calls: list[LLMCallMetrics]


class LLMValidationError(ValueError):
    """Raised when JSON validation fails on both allowed attempts."""

    def __init__(self, message: str, calls: list[LLMCallMetrics]):
        super().__init__(message)
        self.calls = calls


class LLMClient:
    """Generic client for communicating with LLM models."""

    MAX_TOKENS = 4096
    DEFAULT_TEMPERATURE = 0.7

    def __init__(self, adapter: BaseLLMAdapter):
        self.adapter = adapter

    @staticmethod
    def _validate_model(model: LLMModel) -> None:
        if model not in ("albot-cheap", "albot-strong"):
            raise ValueError(f"Unsupported LLM model alias: {model}")

    async def ask_text(
        self,
        model: LLMModel,
        system: str,
        user: str,
    ) -> LLMResult[str]:
        self._validate_model(model)
        request = LLMRequestDto(
            model=model,
            messages=[
                Message(role="system", content=system),
                Message(role="user", content=user),
            ],
            temperature=self.DEFAULT_TEMPERATURE,
            max_tokens=self.MAX_TOKENS,
        )

        start_time = perf_counter()
        try:
            response = await self.adapter.generate(request)
        except Exception as error:
            duration_ms = round((perf_counter() - start_time) * 1000)
            error.calls = [LLMCallMetrics(model, None, None, duration_ms)]
            raise
        duration_ms = round((perf_counter() - start_time) * 1000)

        metrics = LLMCallMetrics(
            model=model,
            prompt_tokens=response.prompt_tokens,
            completion_tokens=response.completion_tokens,
            duration_ms=duration_ms,
        )

        return LLMResult(value=response.content, calls=[metrics])

    async def ask_json(
        self,
        model: LLMModel,
        system: str,
        user: str,
        schema: type[TModel],
    ) -> LLMResult[TModel]:
        """Requests JSON, validates it, and retries once with validation feedback."""
        self._validate_model(model)
        calls: list[LLMCallMetrics] = []
        current_user = user
        last_error: ValidationError | None = None

        for attempt in range(2):
            request = LLMRequestDto(
                model=model,
                messages=[
                    Message(role="system", content=system),
                    Message(role="user", content=current_user),
                ],
                temperature=self.DEFAULT_TEMPERATURE,
                max_tokens=self.MAX_TOKENS,
                response_format={"type": "json_object"},
            )

            start_time = perf_counter()
            try:
                response = await self.adapter.generate(request)
            except Exception as error:
                duration_ms = round((perf_counter() - start_time) * 1000)
                calls.append(LLMCallMetrics(model, None, None, duration_ms))
                error.calls = calls
                raise
            duration_ms = round((perf_counter() - start_time) * 1000)
            calls.append(
                LLMCallMetrics(
                    model=model,
                    prompt_tokens=response.prompt_tokens,
                    completion_tokens=response.completion_tokens,
                    duration_ms=duration_ms,
                )
            )

            try:
                value = schema.model_validate_json(response.content)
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
            f"LLM response failed JSON/schema validation after 2 attempts: {last_error}",
            calls=calls,
        ) from last_error
