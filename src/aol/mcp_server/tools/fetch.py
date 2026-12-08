"""`fetch` tool: download pages with httpx and keep their clean text (Trafilatura).

For every URL and every redirect target, in this order, before any request goes to that host:
    1. do-not-fetch list (guards.DO_NOT_FETCH)   -> blocked
    2. public address only (SSRF protection)     -> blocked  (host not found -> error)
    3. robots.txt allows it (read once per site)  -> robots_disallowed
    4. the GET itself
Each returned page has a `detail` saying why it got its status. Up to 5 pages are fetched in parallel.
"""

import asyncio
import time

import httpx
import trafilatura

from aol.mcp_server.contracts import PagePreview, ToolResult, ToolStatus
from aol.mcp_server.guards import RobotsRules, address_problem, blocked_domain, load_robots, origin_of
from aol.mcp_server.untrusted import guard_for_agent, injection_signals

MAX_URLS = 5
MIN_TEXT_CHARS = 300  # less than this usually means the page is built by JavaScript
PREVIEW_WORDS = 150
MAX_TITLE_CHARS = 300
MAX_REDIRECTS = 5


class Refused(Exception):
    """A check refused the URL before any request was sent to its host."""

    def __init__(self, status: ToolStatus, detail: str) -> None:
        super().__init__(detail)
        self.status = status
        self.detail = detail


class RobotsCache:
    """robots.txt rules per site, read at most once per fetch call (shared by parallel pages)."""

    def __init__(self, client: httpx.AsyncClient) -> None:
        self._client = client
        self._rules: dict[str, asyncio.Task[RobotsRules]] = {}

    async def rules_for(self, url: str) -> RobotsRules:
        origin = origin_of(url)
        if origin not in self._rules:
            self._rules[origin] = asyncio.create_task(load_robots(self._client, origin))
        return await self._rules[origin]


async def check_url(url: str, robots: RobotsCache, user_agent: str) -> None:
    """Run checks 1-3 on one URL. Raises Refused if any check says no."""
    domain = blocked_domain(url)
    if domain:
        raise Refused(ToolStatus.BLOCKED, f"{domain} is on the do-not-fetch list (AGENTS.md rule 8)")
    problem = await address_problem(url)
    if problem:
        raise Refused(ToolStatus.BLOCKED if problem.blocked else ToolStatus.ERROR, problem.reason)
    rules = await robots.rules_for(url)
    if not rules.allows(url, user_agent):
        raise Refused(ToolStatus.ROBOTS_DISALLOWED, f"{rules.reason} disallow {url}")


async def get_with_checked_redirects(
    client: httpx.AsyncClient, url: str, robots: RobotsCache, user_agent: str
) -> httpx.Response:
    """GET with redirects followed by hand, so every hop passes all checks first."""
    current = url
    for _ in range(MAX_REDIRECTS + 1):
        await check_url(current, robots, user_agent)
        resp = await client.get(current, follow_redirects=False)
        if resp.is_redirect and "location" in resp.headers:
            current = str(resp.url.join(resp.headers["location"]))
            continue
        return resp
    raise Refused(ToolStatus.ERROR, f"more than {MAX_REDIRECTS} redirects")


def _page(url: str, status: ToolStatus, detail: str, final_url: str | None = None) -> PagePreview:
    return PagePreview(url=url, status=status, detail=detail, final_url=final_url)


async def fetch_one(client: httpx.AsyncClient, url: str, user_agent: str, robots: RobotsCache) -> PagePreview:
    """Fetch one page and return its status, a short preview, and the reason for its status."""
    try:
        resp = await get_with_checked_redirects(client, url, robots, user_agent)
    except Refused as refused:
        return _page(url, refused.status, refused.detail)
    except httpx.HTTPError as exc:
        return _page(url, ToolStatus.ERROR, f"request failed ({type(exc).__name__})")

    final_url = str(resp.url) if str(resp.url) != url else None
    code = resp.status_code
    if code in (401, 403, 429):
        return _page(url, ToolStatus.BLOCKED, f"site refused the request (HTTP {code})", final_url)
    if code >= 400:
        return _page(url, ToolStatus.ERROR, f"HTTP {code}", final_url)
    content_type = resp.headers.get("content-type", "")
    if "text/html" not in content_type:
        kind = content_type.split(";")[0] or "unknown"
        return _page(url, ToolStatus.UNSUPPORTED_CONTENT, f"not an HTML page ({kind})", final_url)

    text = trafilatura.extract(resp.text, include_comments=False, include_tables=True) or ""
    if len(text) < MIN_TEXT_CHARS:
        detail = f"only {len(text)} characters of text (under {MIN_TEXT_CHARS}): probably built by JavaScript"
        return _page(url, ToolStatus.NEEDS_RENDER, detail, final_url)

    metadata = trafilatura.extract_metadata(resp.text)
    raw_title = getattr(metadata, "title", None) if metadata else None
    # Only the title and preview reach an agent: both are guarded. The full text is only flagged,
    # because quotes are checked word for word against it (ADR 0007).
    title, title_flags = guard_for_agent(raw_title, MAX_TITLE_CHARS) if raw_title else (None, [])
    words = text.split()
    preview, _ = guard_for_agent(" ".join(words[:PREVIEW_WORDS]))
    flags = sorted(set(title_flags) | set(injection_signals(text)))
    # TODO(piece 4): save the snapshot to Postgres (pages + page_snapshots), return its id,
    # and serve from the 7-day cache before fetching.
    return PagePreview(
        url=url,
        status=ToolStatus.OK,
        title=title,
        preview=preview,
        final_url=final_url,
        detail=f"{len(words)} words of clean text",
        injection_flags=flags,
    )


async def fetch(client: httpx.AsyncClient, urls: list[str], user_agent: str) -> ToolResult:
    """Fetch 1-5 pages in parallel. One bad page never fails the others."""
    if not urls or len(urls) > MAX_URLS:
        return ToolResult(status=ToolStatus.INVALID_INPUT, error=f"give 1 to {MAX_URLS} urls")
    started = time.perf_counter()
    robots = RobotsCache(client)
    pages = await asyncio.gather(*(fetch_one(client, u, user_agent, robots) for u in urls))
    return ToolResult(
        status=ToolStatus.OK,
        data={"pages": [p.model_dump() for p in pages]},
        latency_ms=int((time.perf_counter() - started) * 1000),
    )
