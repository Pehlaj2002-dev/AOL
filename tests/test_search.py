"""search tool: region is added to the query (with a note), never sent as Tavily's country field."""

import json

import httpx
import pytest
import respx

from aol.mcp_server.contracts import ToolStatus
from aol.mcp_server.tools.search import TavilyProvider, search

TAVILY = "https://api.tavily.com/search"


def _sent_body(route: respx.Route) -> dict[str, object]:
    body: dict[str, object] = json.loads(route.calls.last.request.content)
    return body


@pytest.mark.parametrize(
    ("given", "query_sent"),
    [
        ("Pakistan", "Apex Logistics Pakistan"),
        ("PK", "Apex Logistics Pakistan"),
        ("pakistan", "Apex Logistics Pakistan"),
        ("UK", "Apex Logistics United Kingdom"),
    ],
)
@respx.mock
async def test_country_is_added_to_the_query(given: str, query_sent: str) -> None:
    route = respx.post(TAVILY).mock(return_value=httpx.Response(200, json={"results": []}))
    async with httpx.AsyncClient() as client:
        result = await search(TavilyProvider("test-key", client), "Apex Logistics", country=given)
    assert result.status is ToolStatus.OK
    body = _sent_body(route)
    assert body["query"] == query_sent
    assert "country" not in body  # Tavily's country field is not used (see search.py)
    assert result.data["query_sent"] == query_sent
    assert "Added" in result.data["note"]


@respx.mock
async def test_query_that_names_the_country_is_unchanged() -> None:
    route = respx.post(TAVILY).mock(return_value=httpx.Response(200, json={"results": []}))
    async with httpx.AsyncClient() as client:
        result = await search(TavilyProvider("test-key", client), "IT exports from pakistan", country="PK")
    assert _sent_body(route)["query"] == "IT exports from pakistan"
    assert "already mentions Pakistan" in result.data["note"]


@respx.mock
async def test_no_country_means_no_note() -> None:
    route = respx.post(TAVILY).mock(return_value=httpx.Response(200, json={"results": []}))
    async with httpx.AsyncClient() as client:
        result = await search(TavilyProvider("test-key", client), "Apex Logistics")
    body = _sent_body(route)
    assert body["query"] == "Apex Logistics"
    assert "country" not in body
    assert "note" not in result.data


@respx.mock
async def test_unknown_country_is_invalid_input_and_sends_nothing() -> None:
    route = respx.post(TAVILY)
    async with httpx.AsyncClient() as client:
        result = await search(TavilyProvider("test-key", client), "Apex", country="Narnia")
    assert result.status is ToolStatus.INVALID_INPUT
    assert "Narnia" in (result.error or "")
    assert not route.called


async def test_empty_query_is_invalid_input() -> None:
    async with httpx.AsyncClient() as client:
        result = await search(TavilyProvider("test-key", client), "   ")
    assert result.status is ToolStatus.INVALID_INPUT


@respx.mock
async def test_tavily_http_error_is_error_status() -> None:
    respx.post(TAVILY).mock(return_value=httpx.Response(500))
    async with httpx.AsyncClient() as client:
        result = await search(TavilyProvider("test-key", client), "Apex")
    assert result.status is ToolStatus.ERROR


@respx.mock
async def test_hits_are_parsed() -> None:
    respx.post(TAVILY).mock(
        return_value=httpx.Response(
            200,
            json={
                "results": [
                    {
                        "title": "Apex Logistics",
                        "url": "https://www.apexlogistics.pk",
                        "content": "Serving simply",
                        "score": 0.9,
                    }
                ]
            },
        )
    )
    async with httpx.AsyncClient() as client:
        result = await search(TavilyProvider("test-key", client), "Apex")
    hits = result.data["hits"]
    assert hits[0]["url"] == "https://www.apexlogistics.pk"
    assert hits[0]["snippet"] == "Serving simply"
