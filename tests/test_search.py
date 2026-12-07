import json

import httpx
import pytest
import respx

from aol.mcp_server.contracts import SearchHit, ToolStatus
from aol.mcp_server.tools.search import BraveProvider, TavilyProvider, country_code, search


class FakeProvider:
    name = "fake"

    def __init__(self) -> None:
        self.calls: list[dict[str, object]] = []

    async def search(
        self,
        query: str,
        *,
        max_results: int,
        time_range: str | None,
        domains: list[str] | None,
        country: str | None = None,
    ) -> list[SearchHit]:
        self.calls.append({"query": query, "country": country})
        return []


@pytest.mark.parametrize(
    ("name", "code"),
    [("Pakistan", "PK"), ("pakistan", "PK"), ("PK", "PK"), ("UK", "GB"), ("UAE", "AE"), ("USA", "US")],
)
def test_country_code(name: str, code: str) -> None:
    assert country_code(name) == code


def test_unknown_country_code() -> None:
    assert country_code("Narnia") is None


async def test_search_passes_country_to_provider() -> None:
    provider = FakeProvider()
    result = await search(provider, "quick commerce", country="Pakistan")
    assert result.status is ToolStatus.OK
    assert provider.calls == [{"query": "quick commerce", "country": "Pakistan"}]


async def test_search_rejects_unknown_country() -> None:
    provider = FakeProvider()
    result = await search(provider, "quick commerce", country="Narnia")
    assert result.status is ToolStatus.INVALID_INPUT
    assert provider.calls == []


async def test_search_empty_query_is_invalid() -> None:
    result = await search(FakeProvider(), "   ")
    assert result.status is ToolStatus.INVALID_INPUT


@respx.mock
async def test_search_provider_http_error_is_error_status() -> None:
    respx.post("https://api.tavily.com/search").mock(return_value=httpx.Response(500))
    async with httpx.AsyncClient() as client:
        result = await search(TavilyProvider("key", client), "q")
    assert result.status is ToolStatus.ERROR


@respx.mock
async def test_brave_sends_two_letter_country_code() -> None:
    route = respx.get("https://api.search.brave.com/res/v1/web/search").mock(
        return_value=httpx.Response(200, json={"web": {"results": []}})
    )
    async with httpx.AsyncClient() as client:
        await search(BraveProvider("key", client), "q", country="Pakistan")
    assert route.calls.last.request.url.params["country"] == "PK"


@respx.mock
async def test_tavily_sends_lowercase_country_name() -> None:
    route = respx.post("https://api.tavily.com/search").mock(
        return_value=httpx.Response(200, json={"results": []})
    )
    async with httpx.AsyncClient() as client:
        await search(TavilyProvider("key", client), "q", country="UK")
    body = json.loads(route.calls.last.request.read())
    assert body["country"] == "united kingdom"
