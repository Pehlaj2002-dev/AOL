"""AOL tools MCP server (ADR 0001). stdio in V1: `uv run aol-mcp`."""

from typing import Any

import httpx
from mcp.server.mcpserver import MCPServer

from aol.config import get_settings
from aol.mcp_server.tools import fetch as fetch_tool
from aol.mcp_server.tools import search as search_tool

mcp = MCPServer("aol-tools")


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(headers={"User-Agent": get_settings().aol_user_agent}, timeout=15)


@mcp.tool()
async def search(
    query: str,
    max_results: int = 8,
    time_range: str | None = None,
    domains: list[str] | None = None,
    country: str | None = None,
) -> dict[str, Any]:
    """Find web pages for a query. Snippets are for choosing pages to fetch, never for quoting."""
    async with _client() as client:
        provider = search_tool.make_provider(client)
        result = await search_tool.search(provider, query, max_results, time_range, domains, country)
    return result.model_dump()


@mcp.tool()
async def fetch(urls: list[str]) -> dict[str, Any]:
    """Download up to 5 pages, save clean text, return a short preview and status per page."""
    async with _client() as client:
        result = await fetch_tool.fetch(client, urls, get_settings().aol_user_agent)
    return result.model_dump()


# TODO(day 3): extract_facts · TODO(day 4): check_coverage, memory_lookup · optional: render


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
