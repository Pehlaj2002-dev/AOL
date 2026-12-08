"""`aol tool …`: run one research tool by hand and watch it work (`--verbose`).

For development and debugging. These commands call the tool code directly, the same functions the MCP
server exposes, with a traced HTTP client, so every request and response can be seen.
"""

import asyncio
import json
from typing import Annotated, Any

import httpx
import typer
from rich.console import Console
from rich.table import Table

from aol.cli.options import DepthChoice
from aol.config import get_settings
from aol.core.regions import country_name
from aol.core.state import Depth
from aol.harness.budget import Budget, depth_caps
from aol.harness.models import ModelClient
from aol.harness.registry import connect_registry
from aol.harness.tracing import Tracer
from aol.harness.usage import open_usage_log
from aol.mcp_server.contracts import ToolResult, ToolStatus
from aol.mcp_server.store import open_page_store
from aol.mcp_server.tools import extract as extract_tool
from aol.mcp_server.tools import fetch as fetch_tool
from aol.mcp_server.tools import search as search_tool

tool_app = typer.Typer(help="Run one research tool by hand and watch what it does.", no_args_is_help=True)
console = Console()

VerboseOption = Annotated[
    bool,
    typer.Option("--verbose", "-v", help="Show every step: tool inputs, web requests, responses, timing"),
]


def traced_client(tracer: Tracer) -> httpx.AsyncClient:
    """The same client settings the MCP server uses, plus trace hooks."""
    return httpx.AsyncClient(
        headers={"User-Agent": get_settings().aol_user_agent},
        timeout=15,
        event_hooks=tracer.http_hooks(),
    )


async def run_search(
    tracer: Tracer, query: str, max_results: int, country: str | None
) -> tuple[ToolResult, str]:
    """Run the search tool with tracing. Returns the result and the provider name."""
    inputs = {"query": query, "max_results": max_results, "country": country}
    database_url = get_settings().database_url.get_secret_value()
    async with traced_client(tracer) as client, open_page_store(database_url) as (store, store_note):
        provider = search_tool.make_provider(client)
        inputs["provider"] = provider.name
        started = tracer.tool_start("search", inputs)
        result = await search_tool.search(
            provider,
            query,
            max_results=max_results,
            country=country,
            store=store,
            store_note=store_note,
        )
        tracer.tool_end("search", started, inputs, result)
    return result, provider.name


def print_hits(result: ToolResult) -> None:
    hits = result.data.get("hits", [])
    if not hits:
        console.print("[yellow]No results.[/yellow]")
        return
    table = Table(show_lines=False)
    table.add_column("#", justify="right")
    table.add_column("Title")
    table.add_column("URL", overflow="fold")
    table.add_column("Published")
    table.add_column("Page text", justify="right")
    for i, hit in enumerate(hits, 1):
        text = hit.get("page_text")
        size = f"{len(text.split()):,} words" if text else "-"
        if hit.get("snapshot_id"):
            size += "\n[dim]saved[/dim]"
        if hit.get("injection_flags"):
            size += "\n[red]⚠ injection[/red]"
        table.add_row(str(i), hit.get("title", ""), hit.get("url", ""), hit.get("published") or "", size)
    console.print(table)


@tool_app.command("search")
def search_command(
    query: Annotated[str, typer.Argument(help="What to search for")],
    region: Annotated[str | None, typer.Option(help="Country to search in, e.g. Pakistan or PK")] = None,
    max_results: Annotated[int, typer.Option(min=1, max=20, help="How many results to ask for")] = 8,
    verbose: VerboseOption = False,
) -> None:
    """Search the web with the configured provider (AOL_SEARCH_PROVIDER)."""
    country = None
    if region is not None:
        country = country_name(region)
        if country is None:
            raise typer.BadParameter(f"{region!r} is not a known country", param_hint="--region")
    tracer = Tracer(verbose=verbose)
    result, provider = asyncio.run(run_search(tracer, query, max_results, country))
    if result.status is not ToolStatus.OK:
        console.print(f"[red]search failed ({provider}):[/red] {result.error}")
        raise typer.Exit(1)
    note = result.data.get("note")
    if note:
        console.print(f"[yellow]Note:[/yellow] {note}")
    print_hits(result)


# ---- fetch ----

_STATUS_COLOUR = {"ok": "green", "needs_render": "yellow", "unsupported_content": "yellow"}


async def run_fetch(tracer: Tracer, urls: list[str], use_cache: bool = True) -> ToolResult:
    """Run the fetch tool with tracing, saving pages to the store when the database is up."""
    inputs: dict[str, object] = {"urls": urls, "use_cache": use_cache}
    settings = get_settings()
    database_url = settings.database_url.get_secret_value()
    async with traced_client(tracer) as client, open_page_store(database_url) as (store, store_note):
        started = tracer.tool_start("fetch", inputs)
        result = await fetch_tool.fetch(
            client, urls, settings.aol_user_agent, store=store, use_cache=use_cache, store_note=store_note
        )
        tracer.tool_end("fetch", started, inputs, result)
    return result


def print_pages(result: ToolResult) -> None:
    for i, page in enumerate(result.data.get("pages", []), 1):
        status = page["status"]
        colour = _STATUS_COLOUR.get(status, "red")
        console.print(f"\n[bold]{i}.[/bold] [{colour}]{status}[/{colour}]  {page['url']}")
        if page.get("final_url"):
            console.print(f"   [dim]redirected to[/dim] {page['final_url']}")
        if page.get("title"):
            console.print(f"   [dim]title[/dim]  {page['title']}")
        if page.get("detail"):
            console.print(f"   [dim]why[/dim]    {page['detail']}")
        if page.get("snapshot_id"):
            how = "read from cache" if page.get("from_cache") else "saved"
            console.print(f"   [dim]{how}[/dim]  snapshot {page['snapshot_id']}")
        if page.get("injection_flags"):
            flags = ", ".join(page["injection_flags"])
            console.print(
                f"   [red]⚠ looks like a prompt injection[/red] ({flags}); those sentences were removed"
            )
        if page.get("preview"):
            console.print(f"   [dim]preview[/dim] {page['preview']}", soft_wrap=False)


@tool_app.command("fetch")
def fetch_command(
    urls: Annotated[list[str], typer.Argument(help="1 to 5 page URLs")],
    no_cache: Annotated[
        bool, typer.Option("--no-cache", help="Always download, even if saved in the last 7 days")
    ] = False,
    verbose: VerboseOption = False,
) -> None:
    """Download pages and show their status, reason and a preview of the clean text. Pages are saved to
    Postgres, and a page saved in the last 7 days is read from there instead of the web."""
    tracer = Tracer(verbose=verbose)
    result = asyncio.run(run_fetch(tracer, urls, use_cache=not no_cache))
    if result.status is not ToolStatus.OK:
        console.print(f"[red]fetch failed:[/red] {result.error}")
        raise typer.Exit(1)
    note = result.data.get("note")
    if note:
        console.print(f"[yellow]Note:[/yellow] {note}")
    print_pages(result)


# ---- extract ----


async def run_extract(tracer: Tracer, snapshot_id: str, question: str) -> ToolResult:
    """Run extract_facts with tracing: one model call (shown as ◀ model) and the quote check."""
    inputs: dict[str, object] = {"snapshot_id": snapshot_id, "question": question}
    database_url = get_settings().database_url.get_secret_value()
    async with open_page_store(database_url) as (store, store_note), ModelClient(tracer=tracer) as models:
        started = tracer.tool_start("extract_facts", inputs)
        result = await extract_tool.extract_facts(store, models, snapshot_id, question, store_note=store_note)
        tracer.tool_end("extract_facts", started, inputs, result)
    return result


def print_facts(result: ToolResult) -> None:
    data = result.data
    console.print(f"\n[bold]{data.get('url', '')}[/bold]  [dim]snapshot {data.get('snapshot_id')}[/dim]")
    if data.get("injection_flags"):
        console.print(
            f"[red]⚠ page looks like it holds instructions:[/red] {', '.join(data['injection_flags'])}"
        )
    if data.get("cut"):
        console.print(
            "[yellow]Page was longer than the model's input limit; only the start was read.[/yellow]"
        )
    facts = data.get("facts", [])
    if not facts:
        console.print("[yellow]No facts kept.[/yellow]")
    for i, fact in enumerate(facts, 1):
        date = f"  [dim]{fact['event_date']}[/dim]" if fact.get("event_date") else ""
        console.print(f"\n[green]{i}.[/green] {fact['fact']}{date}")
        console.print(f'   [dim]"{fact["quote"]}"[/dim]')
    for item in data.get("rejected", []):
        console.print(f'[red]✗ rejected[/red] ({item["reason"]}): [dim]"{item["quote"]}"[/dim]')


@tool_app.command("extract")
def extract_command(
    snapshot_id: Annotated[str, typer.Argument(help="A saved snapshot id (shown by `aol tool fetch`)")],
    question: Annotated[str, typer.Argument(help="The research question the facts should help answer")],
    verbose: VerboseOption = False,
) -> None:
    """Pull quote-checked facts from one saved page with the local text model, and save them."""
    tracer = Tracer(verbose=verbose)
    result = asyncio.run(run_extract(tracer, snapshot_id, question))
    if result.status is not ToolStatus.OK:
        console.print(f"[red]extract failed ({result.status.value}):[/red] {result.error}")
        raise typer.Exit(1)
    print_facts(result)


# ---- through the registry and the MCP server ----


@tool_app.command("list")
def list_command() -> None:
    """List the tools the MCP server offers, as the harness discovers them (over stdio)."""
    asyncio.run(_list_tools())


async def _list_tools() -> None:
    async with connect_registry(Budget.for_depth("standard")) as registry:
        for spec in registry.tools.values():
            console.print(f"\n[bold]{spec.name}[/bold]  {spec.description}")
            required = set(spec.input_schema.get("required", []))
            for arg, schema in spec.input_schema.get("properties", {}).items():
                kind = schema.get("type") or " | ".join(
                    str(option.get("type")) for option in schema.get("anyOf", [])
                )
                extra = "required" if arg in required else f"default {json.dumps(schema.get('default'))}"
                console.print(f"   {arg:<12} {kind:<16} [dim]{extra}[/dim]")


def _parse_calls(pairs: list[str]) -> list[tuple[str, dict[str, Any]]]:
    if len(pairs) % 2:
        raise typer.BadParameter('give NAME JSON pairs, e.g. search \'{"query": "Apex"}\'')
    calls: list[tuple[str, dict[str, Any]]] = []
    for name, raw in zip(pairs[::2], pairs[1::2], strict=True):
        try:
            args = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise typer.BadParameter(f"{name}: arguments are not valid JSON ({exc.msg})") from exc
        if not isinstance(args, dict):
            raise typer.BadParameter(f"{name}: arguments must be a JSON object")
        calls.append((name, args))
    return calls


def print_result(name: str, result: ToolResult) -> None:
    status = result.status.value
    colour = "green" if result.status is ToolStatus.OK else "red"
    console.print(f"\n[bold]{name}[/bold] [{colour}]{status}[/{colour}]")
    if result.error:
        console.print(f"   [red]{result.error}[/red]")
    note = result.data.get("note")
    if note:
        console.print(f"[yellow]Note:[/yellow] {note}")
    for skipped in result.data.get("skipped", []):
        console.print(f"   [yellow]skipped[/yellow] {skipped['url']}  [dim]{skipped['reason']}[/dim]")
    if result.status is ToolStatus.OK and name == "search":
        print_hits(result)
    elif result.status is ToolStatus.OK and name == "fetch":
        print_pages(result)
    left = result.data.get("budget_left", {})
    pages, rounds, searches = (left.get(k) for k in ("pages", "rounds", "searches"))
    console.print(f"   [dim]budget left: {pages} pages, {searches} searches, {rounds} rounds[/dim]")


@tool_app.command("call")
def call_command(
    calls: Annotated[
        list[str],
        typer.Argument(help='NAME JSON pairs, run in order in one job, e.g. search \'{"query": "Apex"}\''),
    ],
    depth: Annotated[
        DepthChoice, typer.Option(case_sensitive=False, help="Budget size")
    ] = DepthChoice.standard,
    verbose: VerboseOption = False,
) -> None:
    """Run tool calls the way an agent will: through the registry's checks, over MCP, to the server.

    The calls share one job, so you can watch the per-job checks: a repeated query is refused, a URL
    fetched twice is skipped, and fetch only takes URLs that an earlier search in the same job returned.
    """
    parsed = _parse_calls(calls)
    tracer = Tracer(verbose=verbose)
    asyncio.run(_run_calls(parsed, Budget.for_depth(depth.value), tracer))


async def _run_calls(calls: list[tuple[str, dict[str, Any]]], budget: Budget, tracer: Tracer) -> None:
    database_url = get_settings().database_url.get_secret_value()
    async with open_usage_log(database_url) as (usage, usage_note):
        if usage_note:
            console.print(f"[yellow]Note:[/yellow] {usage_note}")
        async with connect_registry(budget, tracer, usage=usage) as registry:
            for name, args in calls:
                print_result(name, await registry.call(name, args))


@tool_app.command("budget")
def budget_command() -> None:
    """Show the per-job limits by depth and today's searches against the daily limit."""
    asyncio.run(_show_budget())


async def _show_budget() -> None:
    settings = get_settings()
    table = Table(title="Per job (by --depth)")
    for column in ("depth", "rounds", "pages", "searches"):
        table.add_column(column, justify="right" if column != "depth" else "left")
    depths: tuple[Depth, ...] = ("quick", "standard", "deep")
    for depth in depths:
        caps = depth_caps(depth, settings)
        table.add_row(depth, *(str(caps[k]) for k in ("rounds", "pages", "searches")))
    console.print(table)
    async with open_usage_log(settings.database_url.get_secret_value()) as (usage, note):
        if usage is None:
            console.print(f"[yellow]{note}[/yellow]")
            return
        used = await usage.today()
    console.print(f"Searches today: {used.searches} of {settings.aol_daily_searches} (AOL_DAILY_SEARCHES)")
