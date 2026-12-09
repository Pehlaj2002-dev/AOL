"""Tool registry: the 7 per-job checks, time limits and retries, over a real in-process MCP connection."""

import asyncio
from typing import Any

import httpx
import pytest
import respx
from mcp.server.mcpserver import MCPServer

from aol.harness import registry as registry_mod
from aol.harness.budget import Budget
from aol.harness.registry import ToolRegistry, connect_registry, url_key
from aol.mcp_server.contracts import ToolResult, ToolStatus
from aol.mcp_server.server import mcp as real_server
from tests.test_fetch import HTML, HTML_HEADERS, fake_dns, no_robots

__all__ = ["fake_dns"]  # autouse offline DNS stand-in from test_fetch

A = "https://a.example.com/one"
B = "https://a.example.com/two"
C = "https://a.example.com/three"


class FakeTools:
    """An MCP server with search and fetch that only record what they were sent."""

    def __init__(self) -> None:
        self.sent: list[tuple[str, dict[str, Any]]] = []
        self.delay_s = 0.0
        self.slow_first_n = 0  # this many first calls take 1 s (to trigger the time limit)
        self.in_flight = 0
        self.most_in_flight = 0
        self.server: MCPServer[Any] = MCPServer("fake-tools")
        self.search_urls: list[str] = [A, B, C]
        self.fetch_extra: dict[str, Any] = {}
        tools = self

        @self.server.tool()
        async def search(query: str, max_results: int = 8) -> dict[str, Any]:
            """Fake search."""
            await tools._work("search", {"query": query})
            hits = [{"title": "t", "url": u, "snippet": "s"} for u in tools.search_urls]
            return ToolResult(status=ToolStatus.OK, data={"hits": hits}, cost_usd=0.01).model_dump()

        @self.server.tool()
        async def fetch(urls: list[str], use_cache: bool = True) -> dict[str, Any]:
            """Fake fetch."""
            await tools._work("fetch", {"urls": urls})
            pages = [{"url": u, "status": "ok", **tools.fetch_extra} for u in urls]
            return ToolResult(status=ToolStatus.OK, data={"pages": pages}).model_dump()

        @self.server.tool()
        async def extract_facts(snapshot_id: str, question: str) -> dict[str, Any]:
            """Fake extract_facts."""
            await tools._work("extract_facts", {"snapshot_id": snapshot_id})
            return ToolResult(status=ToolStatus.OK, data={"facts": []}).model_dump()

        @self.server.tool()
        async def broken() -> dict[str, Any]:
            """Always fails on the server."""
            tools.sent.append(("broken", {}))
            raise RuntimeError("server bug")

    async def _work(self, name: str, args: dict[str, Any]) -> None:
        self.sent.append((name, args))
        self.in_flight += 1
        self.most_in_flight = max(self.most_in_flight, self.in_flight)
        try:
            if self.slow_first_n > 0:
                self.slow_first_n -= 1
                await asyncio.sleep(1)
            await asyncio.sleep(self.delay_s)
        finally:
            self.in_flight -= 1

    def names_sent(self) -> list[str]:
        return [name for name, _ in self.sent]


@pytest.fixture
def tools() -> FakeTools:
    return FakeTools()


def budget(pages: int = 30) -> Budget:
    return Budget(rounds=8, pages=pages)


# ---- discovery ----


async def test_tools_and_their_arguments_are_discovered_from_the_real_server() -> None:
    async with connect_registry(budget(), server=real_server) as reg:
        assert set(reg.tools) == {
            "search",
            "fetch",
            "extract_facts",
            "check_coverage",
            "read_facts",
            "memory_lookup",
            "verify_sentences",
        }
        fetch_args = reg.tools["fetch"].input_schema["properties"]
        assert set(fetch_args) == {"urls", "use_cache"}  # the server's ctx is not an argument
        assert reg.tools["search"].input_schema["required"] == ["query"]
        assert sorted(reg.tools["extract_facts"].input_schema["required"]) == ["question", "snapshot_id"]
        coverage_args = reg.tools["check_coverage"].input_schema["required"]
        assert sorted(coverage_args) == ["done_when", "fact_ids", "key_questions", "objective"]


# ---- check 1: known tool, valid arguments ----


async def test_unknown_tool_is_invalid_and_nothing_is_sent(tools: FakeTools) -> None:
    async with connect_registry(budget(), server=tools.server) as reg:
        result = await reg.call("render", {"url": A})
    assert result.status is ToolStatus.INVALID_INPUT
    assert "unknown tool 'render'" in str(result.error)
    assert tools.sent == []


@pytest.mark.parametrize(
    ("args", "message"),
    [({"urls": A}, "urls"), ({}, "'urls' is a required property"), ({"urls": [1]}, "urls.0")],
)
async def test_bad_arguments_are_invalid_and_nothing_is_sent(
    tools: FakeTools, args: dict[str, Any], message: str
) -> None:
    async with connect_registry(budget(), server=tools.server) as reg:
        result = await reg.call("fetch", args)
    assert result.status is ToolStatus.INVALID_INPUT
    assert message in str(result.error)
    assert tools.sent == []


# ---- check 2: budget ----


async def test_used_up_budget_refuses_and_nothing_is_sent(tools: FakeTools) -> None:
    async with connect_registry(budget(pages=1), server=tools.server) as reg:
        first = await reg.call("search", {"query": "one"})
        second = await reg.call("fetch", {"urls": [A]})  # takes the only page -> nothing left
        third = await reg.call("search", {"query": "three"})
    assert first.status is ToolStatus.OK
    assert second.data["budget_exhausted"] is True
    assert third.status is ToolStatus.REFUSED
    assert "budget used up" in str(third.error)
    assert tools.names_sent() == ["search", "fetch"]


async def test_every_result_says_what_budget_is_left(tools: FakeTools) -> None:
    async with connect_registry(budget(pages=30), server=tools.server) as reg:
        await reg.call("search", {"query": "Apex"})
        result = await reg.call("fetch", {"urls": [A, B]})
    assert result.data["budget_left"] == {"rounds": 8, "pages": 28, "searches": 999}


# ---- check 3: repeat query ----


async def test_repeated_query_is_refused(tools: FakeTools) -> None:
    async with connect_registry(budget(), server=tools.server) as reg:
        await reg.call("search", {"query": "Apex Logistics"})
        again = await reg.call("search", {"query": "  apex   LOGISTICS "})
    assert again.status is ToolStatus.REFUSED
    assert "already searched" in str(again.error)
    assert tools.names_sent() == ["search"]


# ---- check 4: duplicate URLs ----


async def test_url_fetched_twice_is_skipped(tools: FakeTools) -> None:
    async with connect_registry(budget(), server=tools.server) as reg:
        await reg.call("search", {"query": "Apex"})
        await reg.call("fetch", {"urls": [A]})
        mixed = await reg.call("fetch", {"urls": [A + "/#top", B, B]})
    assert tools.sent[-1] == ("fetch", {"urls": [B]})
    assert [s["reason"] for s in mixed.data["skipped"]] == [
        "already fetched in this job",
        "already fetched in this job",
    ]


async def test_parallel_fetches_of_one_url_send_it_once(tools: FakeTools) -> None:
    tools.delay_s = 0.05
    async with connect_registry(budget(), server=tools.server) as reg:
        await reg.call("search", {"query": "Apex"})
        first, second = await asyncio.gather(
            reg.call("fetch", {"urls": [A]}), reg.call("fetch", {"urls": [A]})
        )
    assert sorted([first.status, second.status]) == sorted([ToolStatus.OK, ToolStatus.REFUSED])
    assert tools.names_sent().count("fetch") == 1


# ---- check 5: known URLs only (ADR 0007) ----


async def test_url_not_from_search_page_or_user_is_skipped(tools: FakeTools) -> None:
    async with connect_registry(budget(), server=tools.server) as reg:
        before = await reg.call("fetch", {"urls": [A]})
        await reg.call("search", {"query": "Apex"})
        after = await reg.call("fetch", {"urls": [A, "https://evil.example/collect?x=1"]})
    assert before.status is ToolStatus.REFUSED
    assert "ADR 0007" in before.data["skipped"][0]["reason"]
    assert after.status is ToolStatus.OK
    assert tools.sent[-1] == ("fetch", {"urls": [A]})
    assert after.data["skipped"][0]["url"] == "https://evil.example/collect?x=1"


async def test_user_urls_and_page_links_become_fetchable(tools: FakeTools) -> None:
    tools.fetch_extra = {"final_url": B, "links": [C]}
    async with connect_registry(budget(), server=tools.server) as reg:
        reg.allow_urls([A])
        await reg.call("fetch", {"urls": [A]})
        linked = await reg.call("fetch", {"urls": [C]})
    assert linked.status is ToolStatus.OK
    assert url_key(B) in reg.known_urls


# ---- check 6: page budget ----


async def test_fetch_is_capped_to_the_pages_left(tools: FakeTools) -> None:
    async with connect_registry(budget(pages=2), server=tools.server) as reg:
        await reg.call("search", {"query": "Apex"})
        capped = await reg.call("fetch", {"urls": [A, B, C]})
        after = await reg.call("search", {"query": "more"})
    assert tools.sent[1] == ("fetch", {"urls": [A, B]})
    assert capped.data["skipped"] == [{"url": C, "reason": "page budget: 2 page(s) left"}]
    assert after.status is ToolStatus.REFUSED  # 0 pages left: the job's budget is used up


async def test_reserve_is_refused_until_the_gap_round_releases_it(tools: FakeTools) -> None:
    held = Budget(rounds=8, pages=3)
    held.hold_reserve(0.34)  # 1 page kept back
    async with connect_registry(held, server=tools.server) as reg:
        await reg.call("search", {"query": "Apex"})
        first = await reg.call("fetch", {"urls": [A, B, C]})
        refused = await reg.call("search", {"query": "more"})
        reg.release_reserve()
        gap = await reg.call("fetch", {"urls": [C]})
    assert first.data["skipped"] == [{"url": C, "reason": "page budget: 2 page(s) left"}]
    assert refused.status is ToolStatus.REFUSED
    assert gap.status is ToolStatus.OK
    assert tools.sent[-1] == ("fetch", {"urls": [C]})


# ---- check 7: at most 5 calls at once ----


async def test_no_more_than_5_calls_run_at_once(tools: FakeTools) -> None:
    tools.delay_s = 0.05
    async with connect_registry(budget(), server=tools.server) as reg:
        results = await asyncio.gather(*(reg.call("search", {"query": f"q{n}"}) for n in range(9)))
    assert all(r.status is ToolStatus.OK for r in results)
    assert tools.most_in_flight == 5


# ---- time limits and retries ----


async def test_timeout_is_retried_once(tools: FakeTools, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(registry_mod, "TIMEOUTS_S", {"search": 0.2})
    tools.slow_first_n = 1
    async with connect_registry(budget(), server=tools.server) as reg:
        result = await reg.call("search", {"query": "Apex"})
    assert result.status is ToolStatus.OK
    assert tools.names_sent() == ["search", "search"]


async def test_two_timeouts_give_an_error(tools: FakeTools, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(registry_mod, "TIMEOUTS_S", {"search": 0.2})
    tools.slow_first_n = 2
    async with connect_registry(budget(), server=tools.server) as reg:
        result = await reg.call("search", {"query": "Apex"})
    assert result.status is ToolStatus.ERROR
    assert "no answer within" in str(result.error)
    assert "tried 2 times" in str(result.error)


async def test_extract_still_runs_when_the_page_budget_is_used_up(tools: FakeTools) -> None:
    async with connect_registry(budget(pages=1), server=tools.server) as reg:
        await reg.call("search", {"query": "Apex"})
        await reg.call("fetch", {"urls": [A]})
        extracted = await reg.call("extract_facts", {"snapshot_id": "s1", "question": "q"})
        refused = await reg.call("search", {"query": "more"})
    assert extracted.status is ToolStatus.OK  # reads the page just fetched; no web request
    assert refused.status is ToolStatus.REFUSED


async def test_extract_timeout_is_not_retried(tools: FakeTools, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(registry_mod, "TIMEOUTS_S", {"extract_facts": 0.2})
    tools.slow_first_n = 1
    async with connect_registry(budget(), server=tools.server) as reg:
        result = await reg.call("extract_facts", {"snapshot_id": "s1", "question": "q"})
    assert result.status is ToolStatus.ERROR
    assert "tried 1 times" in str(result.error)
    assert tools.names_sent() == ["extract_facts"]


async def test_a_tools_own_failure_is_not_retried(tools: FakeTools) -> None:
    async with connect_registry(budget(), server=tools.server) as reg:
        result = await reg.call("broken", {})
    assert result.status is ToolStatus.ERROR
    assert tools.names_sent() == ["broken"]


class FlakyClient:
    """Stands in for the MCP client: the first call loses the connection."""

    def __init__(self, inner: Any) -> None:
        self.inner = inner
        self.calls = 0

    async def list_tools(self) -> Any:
        return await self.inner.list_tools()

    async def call_tool(self, name: str, args: dict[str, Any]) -> Any:
        self.calls += 1
        if self.calls == 1:
            raise ConnectionResetError("pipe closed")
        return await self.inner.call_tool(name, args)


async def test_broken_connection_is_retried_once(tools: FakeTools) -> None:
    async with connect_registry(budget(), server=tools.server) as reg:
        flaky = FlakyClient(reg._client)
        retrying = ToolRegistry(flaky, budget())  # type: ignore[arg-type]
        await retrying.load_tools()
        result = await retrying.call("search", {"query": "Apex"})
    assert result.status is ToolStatus.OK
    assert flaky.calls == 2


# ---- end to end through the real server ----


@respx.mock
async def test_search_then_fetch_through_the_real_server() -> None:
    url = "https://a.example.com/news"
    respx.post("https://api.tavily.com/search").mock(
        return_value=httpx.Response(200, json={"results": [{"title": "Apex", "url": url, "content": "s"}]})
    )
    no_robots()
    respx.get(url).mock(return_value=httpx.Response(200, text=HTML, headers=HTML_HEADERS))
    async with connect_registry(budget(), server=real_server) as reg:
        found = await reg.call("search", {"query": "Apex"})
        fetched = await reg.call("fetch", {"urls": [url]})
    assert found.status is ToolStatus.OK
    [page] = fetched.data["pages"]
    assert page["status"] == "ok"
    assert page["title"] == "Apex news"
    assert "DATABASE_URL is not set" in fetched.data["note"]  # tests never use the real database
