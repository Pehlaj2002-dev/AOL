"""Live trace of what the research tools do, shown with `--verbose`.

Two levels are traced:
- tool:  a tool starts (name + inputs) and finishes (status, time, cost, short summary of the data)
- http:  every web request a tool sends (method, URL, JSON body) and every response (status, time, size)

Headers are never printed (they carry API keys), and URL query parameters that look like secrets are masked.
Every event is also kept in `Tracer.events`, so a later step can save them to `agent_steps` (FR12).

TODO(day 4): save events to agent_steps; structlog with job_id and step_id.
"""

import json
import time
from dataclasses import dataclass, field
from typing import Any

import httpx
from rich.console import Console
from rich.markup import escape

from aol.mcp_server.contracts import ToolResult, ToolStatus

MAX_SHOWN_CHARS = 300  # long values are cut in the live view (events keep the full value)
_SECRET_PARAMS = {"key", "api_key", "apikey", "token", "access_token", "secret", "password"}
_STARTED = "aol_trace_started"


@dataclass
class TraceEvent:
    """One traced step. `detail` holds the full inputs / request / summary for that step."""

    kind: str  # "tool", "model", "check" or "http"
    name: str  # tool name, or "GET https://…"
    status: str  # tool status ("ok", "error", …) or HTTP status code
    ms: int
    detail: dict[str, Any] = field(default_factory=dict)


def _short(value: object) -> str:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
    return text if len(text) <= MAX_SHOWN_CHARS else text[:MAX_SHOWN_CHARS] + "…"


def safe_url(url: httpx.URL) -> str:
    """URL with secret-looking query parameters masked."""
    params = [(k, "***" if k.lower() in _SECRET_PARAMS else v) for k, v in url.params.multi_items()]
    return str(url.copy_with(params=params)) if params else str(url)


_NOT_SUMMARIZED = {"budget_left"}  # shown separately by the caller


def summarize(result: ToolResult) -> str:
    """One line describing what a tool returned, e.g. '8 hits' or 'pages: 3'."""
    if result.error:
        return result.error
    parts = []
    for key, value in result.data.items():
        if key in _NOT_SUMMARIZED:
            continue
        parts.append(f"{len(value)} {key}" if isinstance(value, list) else f"{key}={value}")
    return ", ".join(parts) or "no data"


class Tracer:
    """Collects trace events and, when verbose, prints them as they happen."""

    def __init__(self, *, verbose: bool = False, console: Console | None = None) -> None:
        self.verbose = verbose
        self.console = console or Console(stderr=True, highlight=False)
        self.events: list[TraceEvent] = []

    def _print(self, line: str) -> None:
        if self.verbose:
            self.console.print(line)

    # ---- tool level ----

    def tool_start(self, name: str, inputs: dict[str, Any]) -> float:
        """Show a tool starting. Returns the start time to pass to `tool_end`."""
        shown = "  ".join(f"{k}={_short(v)}" for k, v in inputs.items() if v not in (None, [], {}))
        self._print(f"[bold cyan]▶ tool {name}[/]  {escape(shown)}")
        return time.perf_counter()

    def tool_end(self, name: str, started: float, inputs: dict[str, Any], result: ToolResult) -> None:
        """Show a tool finishing and record the event."""
        ms = int((time.perf_counter() - started) * 1000)
        colour = "green" if result.status is ToolStatus.OK else "red"
        line = f"[bold {colour}]◀ tool {name}[/]  {result.status.value}  {ms} ms"
        self._print(f"{line}  {escape(summarize(result))}")
        self.events.append(
            TraceEvent(
                kind="tool",
                name=name,
                status=result.status.value,
                ms=ms,
                detail={"inputs": inputs, "summary": summarize(result), "error": result.error},
            )
        )

    def check(self, name: str, message: str) -> None:
        """Show a harness check that changed or stopped a tool call (registry.py)."""
        self._print(f"[yellow]  ✋ {name}[/]  {escape(message)}")
        self.events.append(
            TraceEvent(kind="check", name=name, status="refused", ms=0, detail={"why": message})
        )

    # ---- model level ----

    def model_call(
        self,
        name: str,
        model: str,
        status: str,
        tokens_in: int,
        tokens_out: int,
        ms: int,
        detail: dict[str, Any],
    ) -> None:
        """Show a finished model call (harness/models.py) and record it."""
        colour = "green" if status in ("ok", "retried") else "red"
        tokens = f"{tokens_in:,}→{tokens_out:,} tokens"
        self._print(f"[bold {colour}]◀ model {name}[/]  {model}  {status}  {tokens}  {ms / 1000:.1f} s")
        self.events.append(
            TraceEvent(
                kind="model",
                name=name,
                status=status,
                ms=ms,
                detail={"model": model, "tokens_in": tokens_in, "tokens_out": tokens_out, **detail},
            )
        )

    # ---- http level ----

    def http_hooks(self) -> dict[str, list[Any]]:
        """`event_hooks` for an httpx.AsyncClient, so every request the tools send is traced."""
        return {"request": [self._on_request], "response": [self._on_response]}

    async def _on_request(self, request: httpx.Request) -> None:
        request.extensions[_STARTED] = time.perf_counter()
        line = f"  [dim]→[/] {request.method} {escape(safe_url(request.url))}"
        body = self._json_body(request)
        if body is not None:
            line += f"\n      [dim]body[/] {escape(_short(body))}"
        self._print(line)

    async def _on_response(self, response: httpx.Response) -> None:
        await response.aread()
        started = response.request.extensions.get(_STARTED, time.perf_counter())
        ms = int((time.perf_counter() - started) * 1000)
        size_kb = len(response.content) / 1024
        name = f"{response.request.method} {safe_url(response.request.url)}"
        colour = "green" if response.status_code < 400 else "red"
        status = f"{response.status_code} {response.reason_phrase}"
        self._print(f"  [dim]←[/] [{colour}]{status}[/]  {ms} ms  {size_kb:.1f} KB")
        self.events.append(
            TraceEvent(
                kind="http",
                name=name,
                status=str(response.status_code),
                ms=ms,
                detail={"body": self._json_body(response.request), "bytes": len(response.content)},
            )
        )

    @staticmethod
    def _json_body(request: httpx.Request) -> object | None:
        if "json" not in request.headers.get("content-type", ""):
            return None
        try:
            body: object = json.loads(request.content)
        except (ValueError, httpx.RequestNotRead):
            return None
        return body
