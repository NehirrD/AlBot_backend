import asyncio

import pytest

from adapters.searxng.searxng_adapter import SearchHit
from features.agent.internal.tool_box import InvalidToolArgsError, ToolBox, UnknownToolError
from features.agent.tools.base import ToolContext
from features.agent.tools.web_search import WebSearchTool


class FakeSearxng:
    """Stands in for SearxngAdapter (no network)."""

    def __init__(self):
        self.calls = []

    async def search(self, query: str, limit: int = 10) -> list[SearchHit]:
        self.calls.append((query, limit))
        hits = [
            SearchHit(title="Lenovo LOQ", url="https://example.com/loq", snippet="RTX 4050, 16 GB"),
            SearchHit(title="Asus TUF", url="https://example.com/tuf", snippet="RTX 3050"),
            SearchHit(title="MSI Katana", url="https://example.com/katana", snippet="RTX 4060"),
        ]
        return hits[:limit]


def _tool_box() -> tuple[ToolBox, FakeSearxng]:
    fake = FakeSearxng()
    return ToolBox([WebSearchTool()], ToolContext(searxng=fake)), fake


def test_unknown_tool_is_rejected():
    tool_box, _ = _tool_box()
    with pytest.raises(UnknownToolError):
        asyncio.run(tool_box.call("does_not_exist", {}))


@pytest.mark.parametrize("raw_args", [{}, {"query": ""}, {"query": "x", "max_results": 0},
                                      {"query": "x", "max_results": "many"}])
def test_invalid_args_are_rejected(raw_args):
    tool_box, fake = _tool_box()
    with pytest.raises(InvalidToolArgsError):
        asyncio.run(tool_box.call("web_search", raw_args))
    assert fake.calls == []  # the tool never ran


def test_web_search_runs_with_fake_adapter():
    tool_box, fake = _tool_box()

    result = asyncio.run(tool_box.call("web_search", {"query": "rtx laptop", "max_results": 2}))

    assert fake.calls == [("rtx laptop", 2)]
    assert result.sources == ["https://example.com/loq", "https://example.com/tuf"]
    assert "1. Lenovo LOQ" in result.content and "2. Asus TUF" in result.content
    assert result.data["query"] == "rtx laptop"
    assert len(result.data["hits"]) == 2


def test_duplicate_tool_names_are_rejected():
    with pytest.raises(ValueError):
        ToolBox([WebSearchTool(), WebSearchTool()], ToolContext(searxng=FakeSearxng()))


def test_web_search_json_schema_shape():
    schema = WebSearchTool.json_schema()

    assert schema["type"] == "function"
    function = schema["function"]
    assert function["name"] == "web_search"
    assert function["description"]
    parameters = function["parameters"]
    assert parameters["type"] == "object"
    assert set(parameters["properties"]) == {"query", "max_results"}
    assert parameters["required"] == ["query"]
    assert parameters["properties"]["max_results"]["default"] == 5
    assert all(p.get("description") for p in parameters["properties"].values())
