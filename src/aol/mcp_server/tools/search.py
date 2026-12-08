"""`search` tool behind a provider interface (ADR 0004)."""

import time
from typing import Protocol

import httpx

from aol.config import get_settings
from aol.core.regions import country_name
from aol.mcp_server.contracts import SearchHit, ToolResult, ToolStatus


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


class TavilyProvider:
    """Tavily search. The synthesized `answer` is always off; snippets are never quotes."""

    name = "tavily"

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
        body: dict[str, object] = {
            "query": query,
            "search_depth": "basic",
            "max_results": max_results,
            "include_answer": False,
            "include_raw_content": False,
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
                title=r.get("title", ""),
                url=r["url"],
                snippet=r.get("content", ""),
                score=r.get("score"),
                published=r.get("published_date"),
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
                title=r.get("title", ""),
                url=r["url"],
                snippet=r.get("description", ""),
                published=r.get("age"),
            )
            for r in results
        ]


def make_provider(client: httpx.AsyncClient) -> SearchProvider:
    settings = get_settings()
    if settings.aol_search_provider == "brave":
        return BraveProvider(settings.brave_api_key.get_secret_value(), client)
    return TavilyProvider(settings.tavily_api_key.get_secret_value(), client)


def with_country(query: str, country: str) -> tuple[str, str]:
    """Add the country to the query unless the query already names it. Returns (query to send, note).

    The note is returned with the results so callers and the trace can see exactly what was searched.
    """
    if country.lower() in query.lower():
        return query, f"Query already mentions {country}; sent unchanged."
    sent = f"{query} {country}"
    return sent, f"Added '{country}' to the query for the region filter: {sent!r}."


async def search(
    provider: SearchProvider,
    query: str,
    max_results: int = 8,
    time_range: str | None = None,
    domains: list[str] | None = None,
    country: str | None = None,
) -> ToolResult:
    """Run one search. `country` may be a name or code ("Pakistan", "PK").

    The region is applied by adding the country name to the query (see `with_country`); the result's
    `data` says what was sent (`query_sent`) and, when a country was given, why (`note`).
    """
    if not query.strip():
        return ToolResult(status=ToolStatus.INVALID_INPUT, error="empty query")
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
    data: dict[str, object] = {"provider": provider.name, "query_sent": sent_query}
    if note:
        data["note"] = note
    data["hits"] = [h.model_dump() for h in hits]
    return ToolResult(
        status=ToolStatus.OK,
        data=data,
        latency_ms=int((time.perf_counter() - started) * 1000),
    )
