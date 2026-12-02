class LLMAdapterError(Exception):
    """Base exception for LLM adapter errors."""


class LLMConnectionError(LLMAdapterError):
    """Raised when connection to LiteLLM Proxy fails."""


class LLMTimeoutError(LLMAdapterError):
    """Raised when an LLM request times out."""


class LLMResponseError(LLMAdapterError):
    """Raised when the LLM response is empty or invalid."""


class LLMAuthenticationError(LLMAdapterError):
    """Raised when authentication with LiteLLM Proxy fails."""


class LLMRateLimitError(LLMAdapterError):
    """Raised when the request or usage limit is exceeded."""


class LLMRequestError(LLMAdapterError):
    """Raised when the request contains invalid or unsupported parameters."""


class LLMProviderError(LLMAdapterError):
    """Raised when the underlying LLM provider returns a server error."""
