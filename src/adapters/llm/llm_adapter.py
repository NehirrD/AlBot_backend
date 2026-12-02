from openai import (
    AsyncOpenAI,
    APIConnectionError,
    APIStatusError,
    APITimeoutError,
    AuthenticationError,
    RateLimitError,
)

from core.config import llm_settings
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


class LLMAdapter(BaseLLMAdapter):
    """Communicates with LiteLLM Proxy instead of individual providers."""

    def __init__(self):
        proxy_base_url = llm_settings.LITELLM_PROXY_URL.rstrip("/")
        if not proxy_base_url.endswith("/v1"):
            proxy_base_url += "/v1"

        self.client = AsyncOpenAI(
            base_url=proxy_base_url, api_key=llm_settings.LITELLM_API_KEY
        )
        self.default_model = llm_settings.LITELLM_MODEL

    async def generate(self, request: LLMRequestDto) -> LLMResponseDto:
        """Sends an LLM request through LiteLLM Proxy."""
        try:
            params = {
                "model": request.model or self.default_model,
                "messages": [message.model_dump() for message in request.messages],
                "temperature": request.temperature,
                "max_tokens": request.max_tokens,
            }
            optional_params = {
                "top_p": request.top_p,
                "stop": request.stop,
                "presence_penalty": request.presence_penalty,
                "frequency_penalty": request.frequency_penalty,
            }
            params.update(
                {
                    key: value
                    for key, value in optional_params.items()
                    if value is not None
                }
            )
            response = await self.client.chat.completions.create(**params)

            if not response.choices:
                raise LLMResponseError("LLM returned no completion choices.")

            choice = response.choices[0]
            content = choice.message.content

            if not isinstance(content, str) or not content.strip():
                raise LLMResponseError("LLM returned an empty or invalid response.")

            return LLMResponseDto(
                content=content,
                model=response.model,
                finish_reason=choice.finish_reason,
                prompt_tokens=response.usage.prompt_tokens if response.usage else None,
                completion_tokens=(
                    response.usage.completion_tokens if response.usage else None
                ),
                reasoning_tokens=(
                    getattr(
                        response.usage.completion_tokens_details,
                        "reasoning_tokens",
                        None,
                    )
                    if response.usage and response.usage.completion_tokens_details
                    else None
                ),
                total_tokens=response.usage.total_tokens if response.usage else None,
            )

        except LLMResponseError:
            raise
        except APITimeoutError as error:
            raise LLMTimeoutError("LiteLLM Proxy request timed out.") from error
        except APIConnectionError as error:
            raise LLMConnectionError("Could not connect to LiteLLM Proxy.") from error
        except AuthenticationError as error:
            raise LLMAuthenticationError(
                "LiteLLM Proxy authentication failed."
            ) from error
        except RateLimitError as error:
            raise LLMRateLimitError("LLM request rate limit exceeded.") from error
        except APIStatusError as error:
            if error.status_code in (400, 404, 422):
                raise LLMRequestError(
                    f"LLM request rejected: HTTP {error.status_code}."
                ) from error
            if error.status_code >= 500:
                raise LLMProviderError(
                    f"LLM provider error: HTTP {error.status_code}."
                ) from error
            raise LLMAdapterError(
                f"LiteLLM Proxy returned HTTP {error.status_code}."
            ) from error
        except Exception as error:
            raise LLMAdapterError(f"Unexpected LLM error: {error}") from error

    async def close(self) -> None:
        """Closes the asynchronous HTTP client."""
        await self.client.close()
