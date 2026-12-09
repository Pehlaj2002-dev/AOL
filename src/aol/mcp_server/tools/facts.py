"""`read_facts` tool: saved facts by id, safe to show an agent.

The research graph keeps only fact ids; the statements and their sources live in the store. Later stages
(angle notes, the writer) need them back, and the core may not open the database itself (AGENTS.md rule 1),
so they ask this tool. Read-only, no model call, no web access.

Statements were written from page text, so each goes through `guard_for_agent`; `flagged` says the
statement or its quote looked like an instruction to an AI (ADR 0007). Quotes are not returned: agents
never need them, and the verify stage checks them in code.
"""

import time
from typing import Any
from urllib.parse import urlsplit

from aol.mcp_server.contracts import ToolResult, ToolStatus
from aol.mcp_server.store import PageStore, StoreError
from aol.mcp_server.untrusted import guard_for_agent

MAX_FACT_IDS = 200
STATEMENT_CHARS = 400


def site_of(url: str) -> str:
    """The site a URL belongs to, as shown to agents: `docs.tavily.com`, without `www.`."""
    host = urlsplit(url).hostname or url
    return host.removeprefix("www.")


def _fail(status: ToolStatus, error: str, started: float) -> ToolResult:
    return ToolResult(status=status, error=error, latency_ms=int((time.perf_counter() - started) * 1000))


async def read_facts(
    store: PageStore | None, fact_ids: list[str], store_note: str | None = None
) -> ToolResult:
    """Return the facts for `fact_ids`, in the order asked; unknown ids count in `missing`. Never raises."""
    started = time.perf_counter()
    ids = list(dict.fromkeys(i for i in fact_ids if i.strip()))
    if not ids:
        return _fail(ToolStatus.INVALID_INPUT, "fact_ids is empty", started)
    if len(ids) > MAX_FACT_IDS:
        return _fail(ToolStatus.INVALID_INPUT, f"at most {MAX_FACT_IDS} fact ids per call", started)
    if store is None:
        return _fail(ToolStatus.ERROR, f"no page store: {store_note or 'database unavailable'}", started)
    try:
        stored = await store.facts(ids)
    except StoreError as exc:
        return _fail(ToolStatus.ERROR, str(exc), started)

    facts: list[dict[str, Any]] = []
    for fact in stored:
        statement, signals = guard_for_agent(fact.statement, STATEMENT_CHARS)
        facts.append(
            {
                "id": fact.id,
                "statement": statement,
                "url": fact.url,
                "site": site_of(fact.url),
                "event_date": fact.event_date,
                "flagged": bool(signals or fact.injection_flags),
            }
        )
    data = {"facts": facts, "missing": len(ids) - len(facts)}
    return ToolResult(status=ToolStatus.OK, data=data, latency_ms=int((time.perf_counter() - started) * 1000))
