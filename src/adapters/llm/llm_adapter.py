import logging
import math

import httpx
from openai import (
    APIConnectionError,
    APIStatusError,
    APITimeoutError,
    AsyncOpenAI,
    AuthenticationError,
    RateLimitError,
)

from adapters.llm.dtos.llm_request_dto import LLMRequestDto
from adapters.llm.dtos.llm_response_dto import LLMResponseDto
from adapters.llm.errors import (
    LLMAdapterError,
    LLMAuthenticationError,
    LLMConnectionError,
    LLMProviderError,
    LLMRateLimitError,
    LLMRequestError,
    LLMResponseError,
    LLMTimeoutError,
)
from adapters.llm.llm_base import BaseLLMAdapter
from core.config import llm_settings

LITELLM_COST_HEADER = "x-litellm-response-cost"
LITELLM_MODEL_ID_HEADER = "x-litellm-model-id"

logger = logging.getLogger(__name__)


class LLMAdapter(BaseLLMAdapter):
    """Communicates with LiteLLM Proxy instead of individual providers."""

    def __init__(self):
        proxy_root_url = llm_settings.LITELLM_PROXY_URL.rstrip("/")
        if proxy_root_url.endswith("/v1"):
            proxy_root_url = proxy_root_url[:-3].rstrip("/")

        self.client = AsyncOpenAI(
            base_url=f"{proxy_root_url}/v1",
            api_key=llm_settings.LITELLM_API_KEY,
        )
        self.model_info_client = httpx.AsyncClient(
            base_url=proxy_root_url,
            headers={"Authorization": f"Bearer {llm_settings.LITELLM_API_KEY}"},
            timeout=10.0,
        )
        self.default_model = llm_settings.LITELLM_MODEL
        self._model_name_cache: dict[str, str] = {}

    async def generate(self, request: LLMRequestDto) -> LLMResponseDto:
        """Sends an LLM request through LiteLLM Proxy."""
        try:
            params = {
                "model": request.model or self.default_model,
                "messages": [message.model_dump(exclude_none=True) for message in request.messages],
                "temperature": request.temperature,
                "max_tokens": request.max_tokens,
            }

            optional_params = {
                "top_p": request.top_p,
                "stop": request.stop,
                "presence_penalty": request.presence_penalty,
                "frequency_penalty": request.frequency_penalty,
                "tools": request.tools,
                "tool_choice": request.tool_choice,
                "response_format": request.response_format,
            }

            params.update(
                {key: value for key, value in optional_params.items() if value is not None}
            )

            # The raw response gives access to the headers: LiteLLM Proxy reports
            # the cost of the call in x-litellm-response-cost.
            raw_response = await self.client.chat.completions.with_raw_response.create(**params)
            response = raw_response.parse()

            cost_usd = self._response_cost(raw_response.headers)
            model = await self._resolve_model_name(raw_response.headers, response.model)

            if not response.choices:
                raise LLMResponseError("LLM returned no completion choices.")

            choice = response.choices[0]
            content = choice.message.content

            if content is not None and not isinstance(content, str):
                raise LLMResponseError("LLM returned an invalid content format.")

            content = content or ""

            raw_tool_calls = choice.message.tool_calls or []
            tool_calls = [
                call.model_dump(mode="json") if hasattr(call, "model_dump") else call
                for call in raw_tool_calls
            ]

            if not content.strip() and not tool_calls:
                raise LLMResponseError("LLM returned an empty or invalid response.")

            usage = response.usage
            completion_details = (
                getattr(usage, "completion_tokens_details", None) if usage else None
            )

            reasoning_tokens = (
                getattr(completion_details, "reasoning_tokens", None)
                if completion_details
                else None
            )

            return LLMResponseDto(
                content=content,
                model=model,
                tool_calls=tool_calls or None,
                finish_reason=choice.finish_reason,
                prompt_tokens=usage.prompt_tokens if usage else None,
                completion_tokens=usage.completion_tokens if usage else None,
                reasoning_tokens=reasoning_tokens,
                total_tokens=usage.total_tokens if usage else None,
                cost_usd=cost_usd,
            )

        except LLMResponseError:
            raise
        except APITimeoutError as error:
            raise LLMTimeoutError("LiteLLM Proxy request timed out.") from error
        except APIConnectionError as error:
            raise LLMConnectionError("Could not connect to LiteLLM Proxy.") from error
        except AuthenticationError as error:
            raise LLMAuthenticationError("LiteLLM Proxy authentication failed.") from error
        except RateLimitError as error:
            raise LLMRateLimitError("LLM request rate limit exceeded.") from error
        except APIStatusError as error:
            if error.status_code in (400, 404, 422):
                raise LLMRequestError(f"LLM request rejected: HTTP {error.status_code}.") from error
            if error.status_code >= 500:
                raise LLMProviderError(f"LLM provider error: HTTP {error.status_code}.") from error
            raise LLMAdapterError(f"LiteLLM Proxy returned HTTP {error.status_code}.") from error
        except Exception as error:
            raise LLMAdapterError(f"Unexpected LLM error: {error}") from error

    async def _resolve_model_name(
        self,
        headers: httpx.Headers,
        fallback_model: str,
    ) -> str:
        """Resolves the actual provider model using LiteLLM's deployment ID."""
        deployment_id = headers.get(LITELLM_MODEL_ID_HEADER)

        if not deployment_id:
            return fallback_model

        cached_model = self._model_name_cache.get(deployment_id)
        if cached_model:
            return cached_model

        try:
            response = await self.model_info_client.get(
                "/model/info",
                params={"litellm_model_id": deployment_id},
            )
            response.raise_for_status()
            payload = response.json()

        except (httpx.HTTPError, ValueError):
            logger.warning(
                "Could not resolve LiteLLM deployment model: %s",
                deployment_id,
                exc_info=True,
            )
            return fallback_model

        for deployment in payload.get("data", []):
            model_info = deployment.get("model_info") or {}
            litellm_params = deployment.get("litellm_params") or {}

            if model_info.get("id") == deployment_id:
                actual_model = litellm_params.get("model")

                if isinstance(actual_model, str) and actual_model:
                    self._model_name_cache[deployment_id] = actual_model
                    return actual_model

        logger.warning(
            "No model configuration found for LiteLLM deployment: %s",
            deployment_id,
        )
        return fallback_model

    @staticmethod
    def _response_cost(headers: httpx.Headers) -> float | None:
        """Returns the response cost in USD, or None if unavailable."""
        value = headers.get(LITELLM_COST_HEADER)

        if value is None:
            return None

        try:
            cost = float(value)
        except (TypeError, ValueError):
            return None

        return cost if math.isfinite(cost) and cost >= 0 else None

    async def close(self) -> None:
        """Closes the asynchronous HTTP clients."""
        await self.client.close()
        await self.model_info_client.aclose()
