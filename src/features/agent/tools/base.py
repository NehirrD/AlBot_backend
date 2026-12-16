"""Tools: one LLM-callable capability = one file in this folder.

Tool vs adapter
---------------
- An **adapter** (``src/adapters/...``) is a technical client for ONE external
  service (SearXNG, Crawl4AI, the LLM proxy). It knows nothing about prompts,
  steps or runs. Example: ``SearxngAdapter.search(query)``.
- A **tool** is a capability the LLM can choose and call. It has a ``name``, a
  ``description`` written for the LLM, and an ``Args`` schema. It composes one
  or more adapters and turns their output into short text the LLM can read.
  Example: ``WebSearchTool`` uses ``SearxngAdapter``.

Tools reach adapters only through ``ToolContext``; they never create adapters
themselves. That keeps tools easy to test with fake adapters.

How to add a new tool
---------------------
1. If the tool needs a new external service, add an adapter under
   ``src/adapters/`` and a field for it on ``ToolContext`` below (and fill that
   field in ``build_tool_context()`` in ``registration.py``).
2. Create ``tools/<your_tool>.py`` with one class::

       class MyTool(BaseTool):
           name = "my_tool"                      # unique, snake_case
           description = "When and why the LLM should call this tool."

           class Args(BaseModel):
               thing: str = Field(description="What the LLM must pass.")

           async def run(self, args: "MyTool.Args", ctx: ToolContext) -> ToolResult:
               ...
               return ToolResult(content="short text for the LLM", data={...}, sources=[...])

3. Add ``MyTool`` to the ``TOOLS`` list in ``registration.py``.

You never validate arguments or handle timeouts yourself: ``internal/tool_box.py``
checks the LLM's arguments against ``Args`` and stops slow tools.
"""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import ClassVar

from pydantic import BaseModel

from adapters.searxng.searxng_adapter import SearxngAdapter


@dataclass
class ToolContext:
    """The adapters that tools may use. Built once in registration.py."""

    searxng: SearxngAdapter


@dataclass
class ToolResult:
    """What a tool returns."""

    content: str  # short text the LLM will read; keep it compact
    data: dict = field(
        default_factory=dict
    )  # structured result for our own code (not sent to the LLM)
    sources: list[str] = field(default_factory=list)  # URLs the answer is based on


class BaseTool(ABC):
    """Base class for every tool. Set name, description and Args, then implement run."""

    name: ClassVar[str]
    description: ClassVar[str]
    Args: ClassVar[type[BaseModel]]

    @abstractmethod
    async def run(self, args: BaseModel, ctx: ToolContext) -> ToolResult: ...

    @classmethod
    def json_schema(cls) -> dict:
        """Returns the OpenAI-style function tool definition built from ``Args``."""
        return {
            "type": "function",
            "function": {
                "name": cls.name,
                "description": cls.description,
                "parameters": cls.Args.model_json_schema(),
            },
        }
