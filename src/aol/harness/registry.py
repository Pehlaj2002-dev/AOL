"""Tool registry: the harness's MCP client and the gatekeeper for every tool call in a job.

    agent ──▶ ToolRegistry (knows the job) ──MCP──▶ aol-mcp server (knows the outside world)

The server enforces the outside-world rules (robots.txt, SSRF, do-not-fetch, page cache). The registry
enforces the per-job rules, which only it can know (AGENTS.md rule 7). Every call passes these checks,
in this order; a check that says no returns a ToolResult with the reason and sends nothing:

    1. known tool, arguments valid against the tool's own schema      -> invalid_input
    2. job budget not used up (rounds, pages)                          -> refused
    3. search: the same query was not already searched in this job,
       and the job's search allowance is not used up                  -> refused
    4. fetch: drop URLs already fetched in this job                    -> skipped
    5. fetch: drop URLs that did not come from a search result, a
       fetched page or the user (ADR 0007: pages cannot invent URLs)   -> skipped
    6. fetch: no more URLs than pages left in the budget               -> skipped
    7. at most 5 calls in flight at once (budget.MAX_PARALLEL_CALLS)  -> waits
    8. search: the daily search limit across jobs (usage.py, ADR 0008) -> refused

Then the call is sent with a time limit and one retry on a timeout or broken connection (never on a
tool's own answer, such as "blocked"). Every result says what budget is left (`data.budget_left`).
"""

import asyncio
import os
import sys
from collections.abc import AsyncIterator, Iterable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from jsonschema import Draft202012Validator
from mcp import Client, StdioServerParameters
from mcp.server.mcpserver import MCPServer
from pydantic import ValidationError

from aol.config import Settings, get_settings
from aol.harness.budget import MAX_PARALLEL_CALLS, Budget, BudgetExceeded
from aol.harness.tracing import Tracer
from aol.harness.usage import UsageLog, over_limit
from aol.mcp_server.contracts import STOPS_JOB, ToolResult, ToolStatus

# per attempt; extract_facts waits on the local model, which may first have to load (Ollama swaps models)
TIMEOUTS_S: dict[str, float] = {
    "search": 30.0,
    "fetch": 60.0,
    "extract_facts": 400.0,
    "check_coverage": 300.0,
    "memory_lookup": 120.0,  # the embedding model may first have to load
    "verify_sentences": 900.0,  # several judge calls, one at a time on the local model
}
DEFAULT_TIMEOUT_S = 60.0
RETRIES = 1  # extra attempts after a timeout or a broken connection
NO_RETRY = {
    "extract_facts",
    "check_coverage",
}  # a timed-out model call would only time out again; the stage moves on
BUDGETED = {"search", "fetch"}  # tools that reach the web; extract_facts only reads pages already saved


@dataclass(frozen=True)
class ToolSpec:
    """A tool as the server describes it: what the model will be shown (day 3)."""

    name: str
    description: str
    input_schema: dict[str, Any]


def url_key(url: str) -> str:
    """The form URLs are compared in: scheme and host lower-cased, no #fragment, no trailing slash."""
    parts = urlsplit(url.strip())
    path = parts.path.rstrip("/")
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), path, parts.query, ""))


def _refused(reason: str, **data: Any) -> ToolResult:
    return ToolResult(status=ToolStatus.REFUSED, error=reason, data=data)


class ToolRegistry:
    """Runs tool calls for one job. Create it with `connect_registry`."""

    def __init__(
        self,
        client: Client,
        budget: Budget,
        tracer: Tracer | None = None,
        usage: UsageLog | None = None,
        settings: Settings | None = None,
    ) -> None:
        self._client = client
        self.budget = budget
        self.tracer = tracer or Tracer()
        self.usage = usage  # None: no database, so only the per-job limits apply
        self.settings = settings or get_settings()
        self.tools: dict[str, ToolSpec] = {}
        self.known_urls: set[str] = set()  # url_key of every URL an agent may fetch
        self._validators: dict[str, Draft202012Validator] = {}
        self._slots = asyncio.Semaphore(MAX_PARALLEL_CALLS)

    async def load_tools(self) -> None:
        """Ask the server which tools it has and what arguments each takes."""
        listed = await self._client.list_tools()
        for tool in listed.tools:
            spec = ToolSpec(tool.name, tool.description or "", dict(tool.input_schema))
            self.tools[tool.name] = spec
            self._validators[tool.name] = Draft202012Validator(spec.input_schema)

    def allow_urls(self, urls: Iterable[str]) -> None:
        """URLs the user gave (in the question or context): agents may fetch them."""
        self.known_urls.update(url_key(u) for u in urls)

    def release_reserve(self) -> None:
        """The gap round starts: the pages and searches held back for it become spendable."""
        if self.budget.release_reserve():
            self.tracer.check("budget", f"gap round: reserve released (left: {self.budget.remaining()})")

    async def call(self, name: str, args: dict[str, Any]) -> ToolResult:
        """Run one tool call through all checks. Never raises: problems come back as a ToolResult."""
        started = self.tracer.tool_start(name, args)
        result = await self._checked_call(name, args)
        result.data["budget_left"] = self.budget.remaining()
        self.tracer.tool_end(name, started, args, result)
        return result

    # ---- the checks ----

    async def _checked_call(self, name: str, args: dict[str, Any]) -> ToolResult:
        problem = self._invalid(name, args)
        if problem:
            self.tracer.check("arguments", problem)
            return ToolResult(status=ToolStatus.INVALID_INPUT, error=problem)
        if name in BUDGETED and self.budget.exhausted():
            reason = f"job budget used up (left: {self.budget.remaining()})"
            self.tracer.check("budget", reason)
            return _refused(reason)
        if name == "search":
            refusal = self._check_search(str(args["query"]))
            if refusal:
                return refusal

        skipped: list[dict[str, str]] = []
        if name == "fetch":
            send, skipped = self._plan_fetch(list(args["urls"]))
            if not send:
                return _refused("no URL left to fetch after the job's checks", skipped=skipped)
            args = {**args, "urls": send}

        refusal = await self._check_daily_searches(name)
        if refusal:
            return refusal

        async with self._slots:
            result = await self._send(name, args)
        await self._record_usage(name, result)
        self._learn_urls(name, result)
        if skipped:
            result.data["skipped"] = skipped
        self._charge(result=result)
        return result

    def _check_search(self, query: str) -> ToolResult | None:
        """Check 3. Takes one search from the allowance at once, so parallel calls cannot overrun it."""
        if self.budget.remaining()["searches"] <= 0:
            reason = f"search allowance used up ({self.budget.searches} per job, some kept for the gap round)"
            self.tracer.check("search budget", reason)
            return _refused(reason)
        if self.budget.is_repeat_query(query):
            reason = f"already searched in this job: {query!r}"
            self.tracer.check("repeat query", reason)
            return _refused(reason)
        self._charge(searches=1)
        return None

    async def _check_daily_searches(self, name: str) -> ToolResult | None:
        """Check 8: the daily search limit across jobs. Only search is limited."""
        if self.usage is None or name != "search":
            return None
        try:
            used = await self.usage.today()
        except Exception as exc:  # the log cannot be read: fail closed, so free search credits are not burnt
            unreadable = f"usage log unreadable ({type(exc).__name__}); searches stop until it is back"
            self.tracer.check("search limit", unreadable)
            return _refused(unreadable, **{STOPS_JOB: True})
        over = over_limit(used, self.settings, searches=1)
        if over:
            self.tracer.check("search limit", over)
            return _refused(over, **{STOPS_JOB: True})
        return None

    async def _record_usage(self, name: str, result: ToolResult) -> None:
        if self.usage is None or name != "search" or result.status is ToolStatus.INVALID_INPUT:
            return
        try:
            await self.usage.record("search", name, searches=1)
        except Exception as exc:  # the search already ran; say it was not counted
            result.data["usage_note"] = f"search not counted ({type(exc).__name__})"
            self.tracer.check("usage log", result.data["usage_note"])

    def _invalid(self, name: str, args: dict[str, Any]) -> str | None:
        if name not in self.tools:
            return f"unknown tool {name!r} (tools: {', '.join(sorted(self.tools))})"
        error = next(iter(self._validators[name].iter_errors(args)), None)
        if error is None:
            return None
        where = ".".join(str(p) for p in error.absolute_path) or "arguments"
        return f"{name}: {where}: {error.message}"

    def _plan_fetch(self, urls: list[str]) -> tuple[list[str], list[dict[str, str]]]:
        """Checks 4-6. Runs without awaiting, so parallel calls cannot both take the same URL or page."""
        send: list[str] = []
        skipped: list[dict[str, str]] = []

        def skip(url: str, reason: str, check: str) -> None:
            skipped.append({"url": url, "reason": reason})
            self.tracer.check(check, f"{url}: {reason}")

        pages_left = int(self.budget.remaining()["pages"])
        for url in urls:
            key = url_key(url)
            if key in self.budget.seen_urls or key in {url_key(u) for u in send}:
                skip(url, "already fetched in this job", "duplicate URL")
            elif key not in self.known_urls:
                skip(url, "not from a search result, a fetched page or the user (ADR 0007)", "unknown URL")
            elif len(send) >= pages_left:
                skip(url, f"page budget: {pages_left} page(s) left", "page budget")
            else:
                send.append(url)
        self.budget.seen_urls.update(url_key(u) for u in send)
        self._charge(pages=len(send))  # charged now, so a parallel call sees the pages as taken
        return send, skipped

    def _charge(self, *, pages: int = 0, searches: int = 0, result: ToolResult | None = None) -> None:
        try:
            self.budget.charge(pages=pages, searches=searches)
        except BudgetExceeded:
            if result is not None:
                result.data["budget_exhausted"] = True

    def _learn_urls(self, name: str, result: ToolResult) -> None:
        """URLs an agent may fetch next: search hits, and where fetched pages ended up or link to."""
        if name == "search":
            self.known_urls.update(url_key(hit["url"]) for hit in result.data.get("hits", []))
        elif name == "fetch":
            for page in result.data.get("pages", []):
                for url in [page.get("final_url"), *page.get("links", [])]:
                    if url:
                        self.known_urls.add(url_key(url))

    # ---- sending ----

    async def _send(self, name: str, args: dict[str, Any]) -> ToolResult:
        """Call the server with a time limit; retry once on a timeout or broken connection."""
        timeout = TIMEOUTS_S.get(name, DEFAULT_TIMEOUT_S)
        last_problem = ""
        attempts = 1 if name in NO_RETRY else RETRIES + 1
        for attempt in range(attempts):
            if attempt:
                self.tracer.check("retry", f"attempt {attempt + 1} after: {last_problem}")
            try:
                answer = await asyncio.wait_for(self._client.call_tool(name, args), timeout)
            except TimeoutError:
                last_problem = f"no answer within {timeout:.0f} s"
                continue
            except Exception as exc:  # a broken connection to the server; anything else is the tool's answer
                last_problem = f"connection problem ({type(exc).__name__}: {exc})"
                continue
            if answer.is_error:
                text = " ".join(getattr(c, "text", "") for c in answer.content).strip()
                return ToolResult(status=ToolStatus.ERROR, error=text or f"{name} failed on the server")
            try:
                return ToolResult.model_validate(answer.structured_content or {})
            except ValidationError:
                return ToolResult(status=ToolStatus.ERROR, error=f"{name} returned an unexpected shape")
        return ToolResult(status=ToolStatus.ERROR, error=f"{name}: {last_problem} (tried {attempts} times)")


def stdio_server() -> StdioServerParameters:
    """Start `aol-mcp` as a subprocess of this Python, in this folder, with this environment."""
    return StdioServerParameters(
        command=sys.executable,
        args=["-m", "aol.mcp_server.server"],
        env=dict(os.environ),
        cwd=os.getcwd(),
    )


@asynccontextmanager
async def connect_registry(
    budget: Budget,
    tracer: Tracer | None = None,
    server: MCPServer[Any] | StdioServerParameters | None = None,
    usage: UsageLog | None = None,
) -> AsyncIterator[ToolRegistry]:
    """Connect to the tools server (stdio subprocess by default; tests pass the server object to run it
    in-process) and yield a registry with its tool list loaded."""
    async with Client(server or stdio_server()) as client:
        registry = ToolRegistry(client, budget, tracer, usage)
        await registry.load_tools()
        yield registry
