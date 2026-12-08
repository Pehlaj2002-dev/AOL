"""AOL tools MCP server (ADR 0001). stdio in V1: `uv run aol-mcp`.

The server owns the outside-world rules (robots.txt, SSRF, do-not-fetch list, page cache, timeouts).
Per-job rules (budget, de-dup, known URLs, parallel limit) live in the harness: harness/registry.py.
The page store is opened once when the server starts and shared by every tool call.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

import httpx
from mcp.server.mcpserver import Context, MCPServer

from aol.config import get_settings
from aol.mcp_server.store import PageStore, open_page_store
from aol.mcp_server.tools import fetch as fetch_tool
from aol.mcp_server.tools import search as search_tool


@dataclass
class ServerState:
    """Shared by every tool call for the life of the server."""

    store: PageStore | None
    store_note: str | None  # why pages are not saved, when store is None


@asynccontextmanager
async def lifespan(server: MCPServer[ServerState]) -> AsyncIterator[ServerState]:
    async with open_page_store(get_settings().database_url.get_secret_value()) as (store, note):
        yield ServerState(store=store, store_note=note)


# WARNING: the server's stderr is the caller's terminal over stdio, so routine INFO lines stay out of it.
mcp: MCPServer[ServerState] = MCPServer("aol-tools", lifespan=lifespan, log_level="WARNING")

ToolContext = Context[ServerState, Any]


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(headers={"User-Agent": get_settings().aol_user_agent}, timeout=15)


def _state(ctx: ToolContext) -> ServerState:
    return ctx.request_context.lifespan_context


@mcp.tool()
async def search(
    ctx: ToolContext,
    query: str,
    max_results: int = 8,
    time_range: str | None = None,
    domains: list[str] | None = None,
    country: str | None = None,
) -> dict[str, Any]:
    """Find web pages for a query. Snippets are for choosing pages to fetch, never for quoting."""
    state = _state(ctx)
    async with _client() as client:
        provider = search_tool.make_provider(client)
        result = await search_tool.search(
            provider,
            query,
            max_results,
            time_range,
            domains,
            country,
            store=state.store,
            store_note=state.store_note,
        )
    return result.model_dump()


FETCH_DESCRIPTION = (
    "Download up to 5 pages, save clean text, return a short preview and status per page. "
    "A page saved in the last 7 days is read from the store (use_cache=false always downloads)."
)


@mcp.tool(description=FETCH_DESCRIPTION)
async def fetch(ctx: ToolContext, urls: list[str], use_cache: bool = True) -> dict[str, Any]:
    state = _state(ctx)
    async with _client() as client:
        result = await fetch_tool.fetch(
            client,
            urls,
            get_settings().aol_user_agent,
            store=state.store,
            use_cache=use_cache,
            store_note=state.store_note,
        )
    return result.model_dump()


# TODO(day 3): extract_facts · TODO(day 4): check_coverage, memory_lookup · optional: render


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
