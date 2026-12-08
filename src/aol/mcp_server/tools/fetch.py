"""`fetch` tool: download pages with httpx and keep their clean text (Trafilatura).

For every URL and every redirect target, in this order, before any request goes to that host:
    1. do-not-fetch list (guards.DO_NOT_FETCH)   -> blocked
    2. public address only (SSRF protection)     -> blocked  (host not found -> error)
    3. robots.txt allows it (read once per site)  -> robots_disallowed
    4. the GET itself
Each returned page has a `detail` saying why it got its status. Up to 5 pages are fetched in parallel.

With a page store (store.py): a page we fetched `ok` in the last 7 days is served from the store with no
request (after the do-not-fetch check, so the list always wins). Every read that reached the site is saved
as a snapshot; URLs refused before any request are not.
"""

import asyncio
import time
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta

import httpx
import trafilatura

from aol.mcp_server.contracts import PagePreview, ToolResult, ToolStatus
from aol.mcp_server.guards import RobotsRules, address_problem, blocked_domain, load_robots, origin_of
from aol.mcp_server.store import CACHE_DAYS, NewSnapshot, PageStore, StoredSnapshot, StoreError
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
        self.after_request = False  # True when a redirect target was refused, after the first request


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
        try:
            await check_url(current, robots, user_agent)
        except Refused as refused:
            refused.after_request = current != url
            raise
        resp = await client.get(current, follow_redirects=False)
        if resp.is_redirect and "location" in resp.headers:
            current = str(resp.url.join(resp.headers["location"]))
            continue
        return resp
    raise Refused(ToolStatus.ERROR, f"more than {MAX_REDIRECTS} redirects")


@dataclass
class Read:
    """What one fetch attempt found: the page to return, and what to save."""

    page: PagePreview
    reached_site: bool = True  # False: refused before any request, so nothing is saved
    http_status: int | None = None
    text: str | None = None
    raw_title: str | None = None
    published_at: date | None = None
    flags: list[str] = field(default_factory=list)


def _failed(
    url: str, status: ToolStatus, detail: str, final_url: str | None = None, code: int | None = None
) -> Read:
    page = PagePreview(url=url, status=status, detail=detail, final_url=final_url)
    return Read(page=page, http_status=code)


def ok_page(
    url: str, text: str, raw_title: str | None, final_url: str | None, detail: str, flags: list[str]
) -> PagePreview:
    """The agent-facing view of a page with text. Only the title and preview reach an agent: both are
    guarded. The full text is never changed, only flagged: quotes are checked against it (ADR 0007)."""
    title, title_flags = guard_for_agent(raw_title, MAX_TITLE_CHARS) if raw_title else (None, [])
    preview, _ = guard_for_agent(" ".join(text.split()[:PREVIEW_WORDS]))
    return PagePreview(
        url=url,
        status=ToolStatus.OK,
        title=title,
        preview=preview,
        final_url=final_url,
        detail=detail,
        injection_flags=sorted(set(flags) | set(title_flags)),
    )


def _published(metadata: object) -> date | None:
    raw = getattr(metadata, "date", None)
    try:
        return date.fromisoformat(str(raw)[:10]) if raw else None
    except ValueError:
        return None


async def download(client: httpx.AsyncClient, url: str, user_agent: str, robots: RobotsCache) -> Read:
    """Fetch one page from the web and return its status, preview and reason, plus the text to save."""
    try:
        resp = await get_with_checked_redirects(client, url, robots, user_agent)
    except Refused as refused:
        read = _failed(url, refused.status, refused.detail)
        read.reached_site = refused.after_request
        return read
    except httpx.HTTPError as exc:
        return _failed(url, ToolStatus.ERROR, f"request failed ({type(exc).__name__})")

    final_url = str(resp.url) if str(resp.url) != url else None
    code = resp.status_code
    if code in (401, 403, 429):
        return _failed(url, ToolStatus.BLOCKED, f"site refused the request (HTTP {code})", final_url, code)
    if code >= 400:
        return _failed(url, ToolStatus.ERROR, f"HTTP {code}", final_url, code)
    content_type = resp.headers.get("content-type", "")
    if "text/html" not in content_type:
        kind = content_type.split(";")[0] or "unknown"
        return _failed(url, ToolStatus.UNSUPPORTED_CONTENT, f"not an HTML page ({kind})", final_url, code)

    text = trafilatura.extract(resp.text, include_comments=False, include_tables=True) or ""
    if len(text) < MIN_TEXT_CHARS:
        detail = f"only {len(text)} characters of text (under {MIN_TEXT_CHARS}): probably built by JavaScript"
        return _failed(url, ToolStatus.NEEDS_RENDER, detail, final_url, code)

    metadata = trafilatura.extract_metadata(resp.text)
    raw_title = getattr(metadata, "title", None) if metadata else None
    flags = injection_signals(text) + (injection_signals(raw_title) if raw_title else [])
    flags = sorted(set(flags))
    detail = f"{len(text.split())} words of clean text"
    page = ok_page(url, text, raw_title, final_url, detail, flags)
    return Read(
        page=page,
        http_status=code,
        text=text,
        raw_title=raw_title,
        published_at=_published(metadata),
        flags=flags,
    )


def _age(fetched_at: datetime) -> str:
    days = (datetime.now(UTC) - fetched_at).days
    if days >= 1:
        return f"{days} day{'s' if days > 1 else ''} ago"
    hours = int((datetime.now(UTC) - fetched_at).total_seconds() // 3600)
    return f"{hours} hour{'s' if hours != 1 else ''} ago" if hours else "under an hour ago"


def from_cache(url: str, snap: StoredSnapshot) -> PagePreview:
    """Rebuild the page from a saved snapshot, exactly as it was first read."""
    detail = f"from cache, fetched {_age(snap.fetched_at)} ({snap.detail})"
    page = ok_page(url, snap.text or "", snap.title, snap.final_url, detail, snap.injection_flags)
    return page.model_copy(update={"snapshot_id": snap.id, "from_cache": True})


async def save(store: PageStore, url: str, read: Read) -> str:
    snapshot = NewSnapshot(
        url=url,
        status=read.page.status,
        http_status=read.http_status,
        title=read.raw_title,
        published_at=read.published_at,
        text=read.text,
        final_url=read.page.final_url,
        detail=read.page.detail,
        injection_flags=read.flags,
    )
    return await store.save(snapshot)


@dataclass
class StoreNotes:
    """Store problems from all pages of one call, reported once."""

    problems: list[str] = field(default_factory=list)


async def fetch_one(
    client: httpx.AsyncClient,
    url: str,
    user_agent: str,
    robots: RobotsCache,
    store: PageStore | None = None,
    use_cache: bool = True,
    notes: StoreNotes | None = None,
) -> PagePreview:
    """One page: the do-not-fetch check, then the 7-day cache, then the web; the result is saved."""
    domain = blocked_domain(url)
    if domain:
        detail = f"{domain} is on the do-not-fetch list (AGENTS.md rule 8)"
        return PagePreview(url=url, status=ToolStatus.BLOCKED, detail=detail)
    notes = notes if notes is not None else StoreNotes()

    if store is not None and use_cache:
        try:
            snap = await store.cached(url, timedelta(days=CACHE_DAYS))
        except StoreError as exc:
            notes.problems.append(str(exc))
            snap = None
        if snap is not None:
            return from_cache(url, snap)

    read = await download(client, url, user_agent, robots)
    if store is None or not read.reached_site:
        return read.page
    try:
        snapshot_id = await save(store, url, read)
    except StoreError as exc:
        notes.problems.append(str(exc))
        return read.page
    return read.page.model_copy(update={"snapshot_id": snapshot_id})


async def fetch(
    client: httpx.AsyncClient,
    urls: list[str],
    user_agent: str,
    store: PageStore | None = None,
    use_cache: bool = True,
    store_note: str | None = None,
) -> ToolResult:
    """Fetch 1-5 pages in parallel. One bad page never fails the others.

    `store` saves every read and serves the 7-day cache (`use_cache=False` always goes to the web).
    Without a store, pages are not saved and `store_note` (e.g. "database unavailable") says why.
    """
    if not urls or len(urls) > MAX_URLS:
        return ToolResult(status=ToolStatus.INVALID_INPUT, error=f"give 1 to {MAX_URLS} urls")
    started = time.perf_counter()
    robots = RobotsCache(client)
    notes = StoreNotes()
    pages = await asyncio.gather(
        *(fetch_one(client, u, user_agent, robots, store, use_cache, notes) for u in urls)
    )
    data: dict[str, object] = {"pages": [p.model_dump() for p in pages]}
    if store is None and store_note:
        data["note"] = store_note
    elif notes.problems:
        data["note"] = "Database problem, some pages not saved: " + "; ".join(sorted(set(notes.problems)))
    return ToolResult(
        status=ToolStatus.OK,
        data=data,
        latency_ms=int((time.perf_counter() - started) * 1000),
    )
