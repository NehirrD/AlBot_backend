"""ToolBox: finds a tool by name, validates its arguments and runs it with a timeout.

Tool writers do not need to read this file; see ``tools/base.py`` instead.
"""

import asyncio

from pydantic import ValidationError

from features.agent.tools.base import BaseTool, ToolContext, ToolResult


class ToolError(Exception):
    """Base class for errors raised by the ToolBox."""


class UnknownToolError(ToolError):
    """The requested tool name is not registered."""


class InvalidToolArgsError(ToolError):
    """The arguments do not match the tool's Args model."""


class ToolTimeoutError(ToolError):
    """The tool did not finish in time."""


class ToolBox:
    # Longer than the adapter timeouts, so a slow service raises its own clear error first.
    def __init__(self, tools: list[BaseTool], ctx: ToolContext, timeout_seconds: float = 30.0):
        self.tools: dict[str, BaseTool] = {}
        for tool in tools:
            if tool.name in self.tools:
                raise ValueError(f"Duplicate tool name: {tool.name}")
            self.tools[tool.name] = tool
        self.ctx = ctx
        self.timeout_seconds = timeout_seconds

    def definitions(self) -> list[dict]:
        """OpenAI-style tool definitions for every tool, in registration order."""
        return [tool.json_schema() for tool in self.tools.values()]

    async def call(self, name: str, raw_args: dict) -> ToolResult:
        """Runs the tool ``name`` with ``raw_args`` (usually the LLM's JSON arguments)."""
        tool = self.tools.get(name)
        if tool is None:
            raise UnknownToolError(f"Unknown tool: {name}")

        try:
            args = tool.Args.model_validate(raw_args)
        except ValidationError as error:
            raise InvalidToolArgsError(f"Invalid arguments for {name}: {error}") from error

        try:
            return await asyncio.wait_for(tool.run(args, self.ctx), timeout=self.timeout_seconds)
        except TimeoutError as error:
            raise ToolTimeoutError(
                f"Tool {name} timed out after {self.timeout_seconds}s"
            ) from error
