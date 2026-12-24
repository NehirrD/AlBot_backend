"""Technical client for SearXNG's JSON search API.

This adapter only talks HTTP to SearXNG. It knows nothing about prompts, steps
or agent runs; tools (see ``features/agent/tools``) build on top of it.
"""

import httpx
from pydantic import BaseModel

from core.config import settings


class SearchHit(BaseModel):
    """One search result."""

    title: str
    url: str
    snippet: str = ""


class SearxngError(Exception):
    """Raised when SearXNG cannot be reached or returns an unusable answer."""


class SearxngAdapter:
    """Calls ``GET {base_url}/search?q=...&format=json`` and returns SearchHit models."""

    def __init__(
        self,
        base_url: str | None = None,
        # Longer than the engine timeout in docker/searxng/settings.yml (20 s).
        timeout_seconds: float = 25.0,
        client: httpx.AsyncClient | None = None,
    ):
        # Creating an AsyncClient does not open a connection; that happens on the first request.
        self.client = client or httpx.AsyncClient(
            base_url=(base_url or settings.SEARXNG_URL).rstrip("/"),
            timeout=timeout_seconds,
        )

    async def search(self, query: str, limit: int = 10) -> list[SearchHit]:
        """Returns at most ``limit`` hits for ``query``."""
        try:
            response = await self.client.get("/search", params={"q": query, "format": "json"})
            response.raise_for_status()
            body = response.json()
        except httpx.HTTPStatusError as error:
            raise SearxngError(f"SearXNG returned HTTP {error.response.status_code}.") from error
        except httpx.HTTPError as error:
            raise SearxngError(f"Could not reach SearXNG: {error}") from error
        except ValueError as error:  # response body is not JSON
            raise SearxngError("SearXNG returned invalid JSON.") from error

        results = body.get("results") if isinstance(body, dict) else None
        if not isinstance(results, list):
            raise SearxngError("SearXNG response has no 'results' list.")

        hits: list[SearchHit] = []
        for item in results:
            if not isinstance(item, dict) or not item.get("url"):
                continue
            hits.append(
                SearchHit(
                    title=str(item.get("title") or ""),
                    url=str(item["url"]),
                    snippet=str(item.get("content") or ""),
                )
            )
            if len(hits) >= limit:
                break
        return hits

    async def close(self) -> None:
        """Closes the underlying HTTP client."""
        await self.client.aclose()
