"""`search` tool behind a provider interface (ADR 0004)."""

import asyncio
import html
import time
from typing import Protocol

import httpx

from aol.config import get_settings
from aol.core.regions import country_name
from aol.mcp_server.contracts import SearchHit, ToolResult, ToolStatus
from aol.mcp_server.guards import blocked_domain
from aol.mcp_server.store import NewSnapshot, PageStore, StoreError
from aol.mcp_server.untrusted import guard_for_agent, injection_signals

MAX_RESULTS_LIMIT = 20  # Tavily's own maximum per search
MAX_TITLE_CHARS = 300
MAX_SNIPPET_CHARS = 600


class SearchProvider(Protocol):
    name: str

    async def search(
        self,
        query: str,
        *,
        max_results: int,
        time_range: str | None,
        domains: list[str] | None,
        country: str | None = None,
    ) -> list[SearchHit]: ...


def plain(text: str) -> str:
    """Decode HTML codes that providers leave in titles and snippets ("&amp;" -> "&").
    Not used on page_text: quotes are checked against it exactly as the provider sent it."""
    return html.unescape(text)


class TavilyProvider:
    """Tavily search. The synthesized `answer` is always off; snippets are never quotes.

    With `page_text=True`, Tavily also returns each result's full page text (plain text) in `page_text`.
    """

    name = "tavily"

    def __init__(self, api_key: str, client: httpx.AsyncClient, *, page_text: bool = True) -> None:
        self._key = api_key
        self._client = client
        self._page_text = page_text

    async def search(
        self,
        query: str,
        *,
        max_results: int,
        time_range: str | None,
        domains: list[str] | None,
        country: str | None = None,
    ) -> list[SearchHit]:
        body: dict[str, object] = {
            "query": query,
            "search_depth": "basic",
            "max_results": max_results,
            "include_answer": False,
            "include_raw_content": "text" if self._page_text else False,
        }
        if time_range:
            body["time_range"] = time_range
        if domains:
            body["include_domains"] = domains
        # `country` is deliberately NOT sent as Tavily's `country` field. search() adds the country to the
        # query instead (see with_country). Test on 2026-12-08, 4 Pakistani queries: the field returned 0 or 1
        # hits on 2 of them and dropped the target company on another; the query form never failed.
        resp = await self._client.post(
            "https://api.tavily.com/search",
            json=body,
            headers={"Authorization": f"Bearer {self._key}"},
            timeout=20,
        )
        resp.raise_for_status()
        return [
            SearchHit(
                title=plain(r.get("title", "")),
                url=r["url"],
                snippet=plain(r.get("content", "")),
                score=r.get("score"),
                published=r.get("published_date"),
                page_text=r.get("raw_content") or None,
            )
            for r in resp.json().get("results", [])
        ]


class BraveProvider:
    """Brave Search API (independent index)."""

    name = "brave"

    def __init__(self, api_key: str, client: httpx.AsyncClient) -> None:
        self._key = api_key
        self._client = client

    async def search(
        self,
        query: str,
        *,
        max_results: int,
        time_range: str | None,
        domains: list[str] | None,
        country: str | None = None,
    ) -> list[SearchHit]:
        q = query
        if domains:
            q += " " + " OR ".join(f"site:{d}" for d in domains)
        params: dict[str, str | int] = {"q": q, "count": max_results}
        if country:
            # TODO(day 2): Brave takes a 2-letter country code; map the name (e.g. Pakistan -> PK).
            params["country"] = country
        # TODO(day 2): map time_range to Brave's `freshness` parameter.
        resp = await self._client.get(
            "https://api.search.brave.com/res/v1/web/search",
            params=params,
            headers={"X-Subscription-Token": self._key, "Accept": "application/json"},
            timeout=20,
        )
        resp.raise_for_status()
        results = resp.json().get("web", {}).get("results", [])
        return [
            SearchHit(
                title=plain(r.get("title", "")),
                url=r["url"],
                snippet=plain(r.get("description", "")),
                published=r.get("age"),
            )
            for r in results
        ]


def make_provider(client: httpx.AsyncClient) -> SearchProvider:
    settings = get_settings()
    if settings.aol_search_provider == "brave":
        return BraveProvider(settings.brave_api_key.get_secret_value(), client)
    return TavilyProvider(
        settings.tavily_api_key.get_secret_value(), client, page_text=settings.aol_search_page_text
    )


def with_country(query: str, country: str) -> tuple[str, str]:
    """Add the country to the query unless the query already names it. Returns (query to send, note).

    The note is returned with the results so callers and the trace can see exactly what was searched.
    """
    if country.lower() in query.lower():
        return query, f"Query already mentions {country}; sent unchanged."
    sent = f"{query} {country}"
    return sent, f"Added '{country}' to the query for the region filter: {sent!r}."


def drop_blocked_hits(hits: list[SearchHit]) -> tuple[list[SearchHit], str | None]:
    """Remove results from sites on the do-not-fetch list (AGENTS.md rule 8), with their page text,
    so an agent never sees them and search cannot get around the list. Says what was removed."""
    removed: dict[str, int] = {}
    kept: list[SearchHit] = []
    for hit in hits:
        domain = blocked_domain(hit.url)
        if domain:
            removed[domain] = removed.get(domain, 0) + 1
        else:
            kept.append(hit)
    if not removed:
        return hits, None
    count = sum(removed.values())
    sites = ", ".join(f"{d} ({n})" if n > 1 else d for d, n in sorted(removed.items()))
    return kept, f"Removed {count} result{'s' if count > 1 else ''} from do-not-fetch sites: {sites}."


def guard_hit(hit: SearchHit) -> SearchHit:
    """Guard the agent-facing title and snippet, and flag injection patterns anywhere in the hit
    (ADR 0007). page_text is not changed: quotes are checked word for word against it."""
    title, title_flags = guard_for_agent(hit.title, MAX_TITLE_CHARS)
    snippet, snippet_flags = guard_for_agent(hit.snippet, MAX_SNIPPET_CHARS)
    text_flags = injection_signals(hit.page_text) if hit.page_text else []
    flags = sorted(set(title_flags) | set(snippet_flags) | set(text_flags))
    return hit.model_copy(update={"title": title, "snippet": snippet, "injection_flags": flags})


async def save_page_texts(store: PageStore, hits: list[SearchHit]) -> tuple[list[SearchHit], str | None]:
    """Save each hit's provider page text as a `provider_extract` snapshot (ADR 0006); set `snapshot_id`.
    Runs before guard_hit, so the stored title and text are exactly what the provider sent."""

    async def save_one(hit: SearchHit) -> SearchHit:
        if not hit.page_text:
            return hit
        snapshot = NewSnapshot(
            url=hit.url,
            status=ToolStatus.OK,
            via="provider_extract",
            title=hit.title or None,
            text=hit.page_text,
            detail=f"{len(hit.page_text.split())} words of page text from the search provider",
            injection_flags=injection_signals(hit.page_text),
        )
        return hit.model_copy(update={"snapshot_id": await store.save(snapshot)})

    try:
        return list(await asyncio.gather(*(save_one(h) for h in hits))), None
    except StoreError as exc:
        return hits, f"Page text not saved: {exc}."


async def search(
    provider: SearchProvider,
    query: str,
    max_results: int = 8,
    time_range: str | None = None,
    domains: list[str] | None = None,
    country: str | None = None,
    store: PageStore | None = None,
    store_note: str | None = None,
) -> ToolResult:
    """Run one search. `country` may be a name or code ("Pakistan", "PK").

    With a `store`, each hit's page text is saved as a snapshot; without one, `store_note` says why not.

    The region is applied by adding the country name to the query (see `with_country`); the result's
    `data` says what was sent (`query_sent`) and, when a country was given, why (`note`).
    """
    if not query.strip():
        return ToolResult(status=ToolStatus.INVALID_INPUT, error="empty query")
    if not 1 <= max_results <= MAX_RESULTS_LIMIT:
        return ToolResult(
            status=ToolStatus.INVALID_INPUT, error=f"max_results must be 1 to {MAX_RESULTS_LIMIT}"
        )
    if country is not None:
        standard = country_name(country)
        if standard is None:
            return ToolResult(status=ToolStatus.INVALID_INPUT, error=f"unknown country: {country!r}")
        country = standard
    sent_query, note = (query, None) if country is None else with_country(query, country)
    started = time.perf_counter()
    try:
        hits = await provider.search(
            sent_query, max_results=max_results, time_range=time_range, domains=domains, country=country
        )
    except httpx.HTTPError as exc:
        return ToolResult(status=ToolStatus.ERROR, error=f"{provider.name}: {exc}")
    hits, dropped = drop_blocked_hits(hits)
    saved_note = store_note if any(h.page_text for h in hits) else None
    if store is not None:
        hits, saved_note = await save_page_texts(store, hits)
    hits = [guard_hit(h) for h in hits]
    data: dict[str, object] = {"provider": provider.name, "query_sent": sent_query}
    notes = [n for n in (note, dropped, saved_note) if n]
    if notes:
        data["note"] = " ".join(notes)
    data["hits"] = [h.model_dump() for h in hits]
    return ToolResult(
        status=ToolStatus.OK,
        data=data,
        latency_ms=int((time.perf_counter() - started) * 1000),
    )
