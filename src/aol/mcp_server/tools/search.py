"""`search` tool behind a provider interface (ADR 0004)."""

import time
from typing import Protocol

import httpx
import pycountry

from aol.config import get_settings
from aol.mcp_server.contracts import SearchHit, ToolResult, ToolStatus

# Common short names that pycountry does not resolve on its own.
_COUNTRY_ALIASES = {"uk": "GB", "uae": "AE"}


def country_code(country: str) -> str | None:
    """ISO 3166 alpha-2 code for a country name or code (e.g. "Pakistan" -> "PK"), or None if unknown."""
    key = country.strip()
    if key.lower() in _COUNTRY_ALIASES:
        return _COUNTRY_ALIASES[key.lower()]
    try:
        return str(pycountry.countries.lookup(key).alpha_2)
    except LookupError:
        return None


def country_name(code: str) -> str:
    """Everyday English name for an alpha-2 code (e.g. "GB" -> "United Kingdom")."""
    country = pycountry.countries.get(alpha_2=code)
    if country is None:
        return code
    return str(getattr(country, "common_name", None) or country.name)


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
        code = country_code(country) if country else None
        if code:
            # Tavily takes a lowercase English name, e.g. "pakistan".
            # TODO(day 2): check names where pycountry and Tavily differ (e.g. South Korea).
            body["country"] = country_name(code).lower()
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
        code = country_code(country) if country else None
        if code:
            params["country"] = code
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


async def search(
    provider: SearchProvider,
    query: str,
    max_results: int = 8,
    time_range: str | None = None,
    domains: list[str] | None = None,
    country: str | None = None,
) -> ToolResult:
    if not query.strip():
        return ToolResult(status=ToolStatus.INVALID_INPUT, error="empty query")
    if country is not None and country_code(country) is None:
        return ToolResult(status=ToolStatus.INVALID_INPUT, error=f"unknown country: {country!r}")
    started = time.perf_counter()
    try:
        hits = await provider.search(
            query, max_results=max_results, time_range=time_range, domains=domains, country=country
        )
    except httpx.HTTPError as exc:
        return ToolResult(status=ToolStatus.ERROR, error=f"{provider.name}: {exc}")
    return ToolResult(
        status=ToolStatus.OK,
        data={"provider": provider.name, "hits": [h.model_dump() for h in hits]},
        latency_ms=int((time.perf_counter() - started) * 1000),
    )
