import asyncio

import httpx
import pytest

from adapters.searxng.searxng_adapter import SearxngAdapter, SearxngError


def _adapter(handler) -> SearxngAdapter:
    client = httpx.AsyncClient(
        base_url="http://searxng.test", transport=httpx.MockTransport(handler)
    )
    return SearxngAdapter(client=client)


def test_search_returns_hits():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/search"
        assert request.url.params["q"] == "rtx laptop"
        assert request.url.params["format"] == "json"
        return httpx.Response(
            200,
            json={
                "results": [
                    {"title": "A", "url": "https://a.test", "content": "snippet a"},
                    {"title": "no url"},
                    {"title": "B", "url": "https://b.test"},
                    {"title": "C", "url": "https://c.test"},
                ]
            },
        )

    hits = asyncio.run(_adapter(handler).search("rtx laptop", limit=2))

    assert [(h.title, h.url, h.snippet) for h in hits] == [
        ("A", "https://a.test", "snippet a"),
        ("B", "https://b.test", ""),
    ]


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(500),
        httpx.Response(200, text="not json"),
        httpx.Response(200, json={"unexpected": True}),
    ],
)
def test_bad_responses_raise_adapter_error(response):
    with pytest.raises(SearxngError):
        asyncio.run(_adapter(lambda request: response).search("q"))


def test_connection_error_raises_adapter_error():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("boom", request=request)

    with pytest.raises(SearxngError):
        asyncio.run(_adapter(handler).search("q"))
