import io
from collections.abc import Iterator

import httpx
import pytest
import respx
from rich.console import Console
from typer.testing import CliRunner

from aol.cli.main import app
from aol.config import get_settings
from aol.harness.tracing import Tracer, safe_url, summarize
from aol.mcp_server.contracts import ToolResult, ToolStatus


def _tracer(verbose: bool = True) -> tuple[Tracer, io.StringIO]:
    out = io.StringIO()
    return Tracer(verbose=verbose, console=Console(file=out, width=200, color_system=None)), out


@respx.mock
async def test_http_requests_and_responses_are_traced() -> None:
    respx.post("https://api.example.com/search").mock(return_value=httpx.Response(200, json={"ok": True}))
    tracer, out = _tracer()
    async with httpx.AsyncClient(event_hooks=tracer.http_hooks()) as client:
        await client.post(
            "https://api.example.com/search",
            json={"query": "Apex"},
            headers={"Authorization": "Bearer secret-key-123"},
        )
    text = out.getvalue()
    assert "→ POST https://api.example.com/search" in text
    assert '"query": "Apex"' in text
    assert "← 200 OK" in text
    assert "secret-key-123" not in text  # headers are never printed
    assert [e.kind for e in tracer.events] == ["http"]
    assert tracer.events[0].status == "200"


def test_secret_query_params_are_masked() -> None:
    url = httpx.URL("https://api.example.com/s?q=apex&api_key=abc123&token=xyz")
    shown = safe_url(url)
    assert "abc123" not in shown
    assert "xyz" not in shown
    assert "q=apex" in shown


def test_tool_start_and_end_are_traced() -> None:
    tracer, out = _tracer()
    started = tracer.tool_start("search", {"query": "Apex", "country": None})
    result = ToolResult(status=ToolStatus.OK, data={"provider": "fake", "hits": [{}, {}, {}]})
    tracer.tool_end("search", started, {"query": "Apex"}, result)
    text = out.getvalue()
    assert "▶ tool search  query=Apex" in text
    assert "country" not in text  # empty inputs are hidden
    assert "◀ tool search  ok" in text
    assert "3 hits" in text
    assert tracer.events[0].kind == "tool"


def test_quiet_tracer_records_but_prints_nothing() -> None:
    tracer, out = _tracer(verbose=False)
    started = tracer.tool_start("search", {"query": "Apex"})
    tracer.tool_end("search", started, {}, ToolResult(status=ToolStatus.ERROR, error="boom"))
    assert out.getvalue() == ""
    assert tracer.events[0].status == "error"


def test_summarize_prefers_error() -> None:
    assert summarize(ToolResult(status=ToolStatus.ERROR, error="no key")) == "no key"


# ---- `aol tool search` ----


@pytest.fixture
def tavily_key(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("AOL_SEARCH_PROVIDER", "tavily")
    monkeypatch.setenv("TAVILY_API_KEY", "test-key-not-real")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.mark.usefixtures("tavily_key")
@respx.mock
def test_tool_search_command_verbose() -> None:
    respx.post("https://api.tavily.com/search").mock(
        return_value=httpx.Response(
            200,
            json={"results": [{"title": "Apex Logistics", "url": "https://apex.example.pk", "content": "x"}]},
        )
    )
    result = CliRunner().invoke(
        app, ["tool", "search", "Apex Logistics", "--verbose"], env={"COLUMNS": "200"}
    )
    assert result.exit_code == 0, result.output
    assert "▶ tool search" in result.output
    assert "→ POST https://api.tavily.com/search" in result.output
    assert "← 200 OK" in result.output
    assert "https://apex.example.pk" in result.output
    assert "test-key-not-real" not in result.output


@pytest.mark.usefixtures("tavily_key")
@respx.mock
def test_tool_search_command_failure_exits_1() -> None:
    respx.post("https://api.tavily.com/search").mock(return_value=httpx.Response(401))
    result = CliRunner().invoke(app, ["tool", "search", "Apex"], env={"COLUMNS": "200"})
    assert result.exit_code == 1
    assert "search failed" in result.output


def test_tool_search_rejects_unknown_region() -> None:
    result = CliRunner().invoke(app, ["tool", "search", "Apex", "--region", "Narnia"], env={"COLUMNS": "200"})
    assert result.exit_code == 2


@pytest.mark.usefixtures("tavily_key")
@respx.mock
def test_tool_search_shows_region_note() -> None:
    respx.post("https://api.tavily.com/search").mock(return_value=httpx.Response(200, json={"results": []}))
    result = CliRunner().invoke(
        app, ["tool", "search", "Apex Logistics", "--region", "pk"], env={"COLUMNS": "200"}
    )
    assert result.exit_code == 0, result.output
    assert "Note: Added 'Pakistan' to the query" in result.output
