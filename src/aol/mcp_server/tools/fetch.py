"""`fetch` tool: download a page with httpx, keep clean text via Trafilatura."""

import time

import httpx
import trafilatura

from aol.mcp_server.contracts import PagePreview, ToolResult, ToolStatus
from aol.mcp_server.guards import is_public_url, robots_allows

MAX_URLS = 5
MIN_TEXT_CHARS = 300  # less than this usually means the page is built by JavaScript
PREVIEW_WORDS = 150
MAX_REDIRECTS = 5


class NonPublicAddress(Exception):
    """The URL (or a redirect target) resolves to a private, loopback or otherwise non-public address."""


class RobotsDisallowed(Exception):
    """robots.txt forbids fetching the URL (or a redirect target)."""


async def _get_following_safe_redirects(
    client: httpx.AsyncClient, url: str, user_agent: str
) -> httpx.Response:
    """GET with manual redirects. Every hop is checked in this order before any request goes to its host:
    1. SSRF check (public address only), 2. robots.txt, 3. the GET itself."""
    current = url
    for _ in range(MAX_REDIRECTS + 1):
        if not await is_public_url(current):
            raise NonPublicAddress(current)
        if not await robots_allows(client, current, user_agent):
            raise RobotsDisallowed(current)
        resp = await client.get(current, follow_redirects=False)
        if resp.is_redirect and "location" in resp.headers:
            current = str(resp.url.join(resp.headers["location"]))
            continue
        return resp
    raise httpx.TooManyRedirects("too many redirects", request=resp.request)


async def fetch_one(client: httpx.AsyncClient, url: str, user_agent: str) -> PagePreview:
    try:
        resp = await _get_following_safe_redirects(client, url, user_agent)
    except NonPublicAddress:
        return PagePreview(url=url, status=ToolStatus.BLOCKED)
    except RobotsDisallowed:
        return PagePreview(url=url, status=ToolStatus.ROBOTS_DISALLOWED)
    except httpx.HTTPError:
        return PagePreview(url=url, status=ToolStatus.ERROR)

    if resp.status_code in (401, 403, 429):
        return PagePreview(url=url, status=ToolStatus.BLOCKED)
    if resp.status_code >= 400:
        return PagePreview(url=url, status=ToolStatus.ERROR)
    if "text/html" not in resp.headers.get("content-type", ""):
        return PagePreview(url=url, status=ToolStatus.UNSUPPORTED_CONTENT)

    text = trafilatura.extract(resp.text, include_comments=False, include_tables=True) or ""
    if len(text) < MIN_TEXT_CHARS:
        return PagePreview(url=url, status=ToolStatus.NEEDS_RENDER)

    # TODO(day 2): save snapshot to Supabase (pages + page_snapshots), return its id,
    # and serve from the 7-day cache before fetching.
    preview = " ".join(text.split()[:PREVIEW_WORDS])
    return PagePreview(url=url, status=ToolStatus.OK, preview=preview)


async def fetch(client: httpx.AsyncClient, urls: list[str], user_agent: str) -> ToolResult:
    if not urls or len(urls) > MAX_URLS:
        return ToolResult(status=ToolStatus.INVALID_INPUT, error=f"give 1 to {MAX_URLS} urls")
    started = time.perf_counter()
    pages = [await fetch_one(client, u, user_agent) for u in urls]  # TODO: gather with a limit
    return ToolResult(
        status=ToolStatus.OK,
        data={"pages": [p.model_dump() for p in pages]},
        latency_ms=int((time.perf_counter() - started) * 1000),
    )
