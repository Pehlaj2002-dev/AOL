"""`aol tool …`: run one research tool by hand and watch it work (`--verbose`).

For development and debugging. These commands call the tool code directly, the same functions the MCP
server exposes, with a traced HTTP client, so every request and response can be seen.
"""

import asyncio
from typing import Annotated

import httpx
import typer
from rich.console import Console
from rich.table import Table

from aol.config import get_settings
from aol.core.regions import country_name
from aol.harness.tracing import Tracer
from aol.mcp_server.contracts import ToolResult, ToolStatus
from aol.mcp_server.store import open_page_store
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
            provider, query, max_results=max_results, country=country, store=store, store_note=store_note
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
