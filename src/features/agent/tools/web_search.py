"""web_search: searches the web through SearXNG."""

from pydantic import BaseModel, Field

from features.agent.tools.base import BaseTool, ToolContext, ToolResult

SNIPPET_MAX_CHARS = 200  # keep each result short so the LLM context stays small


class WebSearchTool(BaseTool):
    name = "web_search"
    description = (
        "Search the web and get a short list of results (title, URL and a short snippet). "
        "Use it to find product pages, reviews, forum posts or specifications that are not "
        "in the data you already have. Write the query the way a shopper would type it "
        "into a search engine."
    )

    class Args(BaseModel):
        query: str = Field(
            min_length=1, description="The search query, e.g. 'Lenovo LOQ RTX 4050 RAM'."
        )
        max_results: int = Field(
            default=5, ge=1, le=10, description="How many results to return (1-10)."
        )

    async def run(self, args: "WebSearchTool.Args", ctx: ToolContext) -> ToolResult:
        hits = await ctx.searxng.search(args.query, limit=args.max_results)

        if not hits:
            content = f"No results found for: {args.query}"
        else:
            lines = []
            for number, hit in enumerate(hits, start=1):
                snippet = hit.snippet[:SNIPPET_MAX_CHARS]
                lines.append(f"{number}. {hit.title}\n   {hit.url}\n   {snippet}")
            content = "\n".join(lines)

        return ToolResult(
            content=content,
            data={"query": args.query, "hits": [hit.model_dump() for hit in hits]},
            sources=[hit.url for hit in hits],
        )
