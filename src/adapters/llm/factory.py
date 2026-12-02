from adapters.llm.llm_adapter import LLMAdapter
from adapters.llm.llm_base import BaseLLMAdapter


def create_llm_adapter() -> BaseLLMAdapter:
    """Creates the configured LLM client."""
    return LLMAdapter()
