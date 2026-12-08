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
    async with traced_client(tracer) as client:
        provider = search_tool.make_provider(client)
        inputs["provider"] = provider.name
        started = tracer.tool_start("search", inputs)
        result = await search_tool.search(provider, query, max_results=max_results, country=country)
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
    for i, hit in enumerate(hits, 1):
        table.add_row(str(i), hit.get("title", ""), hit.get("url", ""), hit.get("published") or "")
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
