"""Memory (FR14): saved facts found again by meaning, within a freshness window.

    embed_facts     every fact `extract_facts` saves is embedded (qwen3-embedding, local) and its vector
                    saved to fact_embeddings. A failure there never loses the fact: it is only not findable
                    by memory until the backfill (`scripts/embed_facts.py`) embeds it
    memory_lookup   the query is embedded (with the retrieval instruction), and the closest facts whose page
                    was read within `max_age_days` come back with their age and similarity

Only vectors from the same embedding model are compared (the `model` column). Statements came from web
pages, so they are guarded before an agent sees them, as in read_facts.
"""

import time
from datetime import UTC, datetime, timedelta
from typing import Any

from aol.config import get_settings
from aol.harness.models import ModelError, Models
from aol.mcp_server.contracts import ToolResult, ToolStatus
from aol.mcp_server.store import PageStore, StoreError
from aol.mcp_server.tools.facts import STATEMENT_CHARS, site_of
from aol.mcp_server.untrusted import guard_for_agent

MAX_LIMIT = 50
DEFAULT_LIMIT = 15
MIN_SIMILARITY = 0.55  # live check, Dec 9: on-topic facts scored 0.76-0.94, off-topic ones 0.19-0.38
OVERFETCH = 3  # the same statement is often saved from several runs: fetch more, keep one of each
MAX_QUERY_CHARS = 1000
MAX_AGE_DAYS = 3650


async def embed_facts(store: PageStore, models: Models, facts: dict[str, str]) -> str | None:
    """Embed statements (id -> statement) and save the vectors. Returns an error or None; never raises."""
    if not facts:
        return None
    try:
        vectors = await models.embed(list(facts.values()), kind="document")
        await store.save_embeddings(dict(zip(facts, vectors, strict=True)), get_settings().aol_embed_model)
    except (ModelError, StoreError) as exc:
        return f"facts saved, but not added to memory: {exc}"
    return None


def _fail(status: ToolStatus, error: str, started: float) -> ToolResult:
    return ToolResult(status=status, error=error, latency_ms=int((time.perf_counter() - started) * 1000))


async def memory_lookup(
    store: PageStore | None,
    models: Models,
    query: str,
    max_age_days: int,
    limit: int = DEFAULT_LIMIT,
    store_note: str | None = None,
    saved_before: str | None = None,
) -> ToolResult:
    """Saved facts close in meaning to `query`, from pages read in the last `max_age_days`. Never raises.
    `saved_before` (ISO time, the job's start) leaves out facts the job itself saved: they are not memory."""
    started = time.perf_counter()
    try:
        before = datetime.fromisoformat(saved_before) if saved_before else None
    except ValueError:
        return _fail(ToolStatus.INVALID_INPUT, "saved_before must be an ISO date and time", started)
    if before is not None and before.tzinfo is None:
        before = before.replace(tzinfo=UTC)
    query = " ".join(query.split())[:MAX_QUERY_CHARS]
    if not query:
        return _fail(ToolStatus.INVALID_INPUT, "query is empty", started)
    if not 1 <= max_age_days <= MAX_AGE_DAYS:
        return _fail(ToolStatus.INVALID_INPUT, f"max_age_days must be 1 to {MAX_AGE_DAYS}", started)
    if not 1 <= limit <= MAX_LIMIT:
        return _fail(ToolStatus.INVALID_INPUT, f"limit must be 1 to {MAX_LIMIT}", started)
    if store is None:
        return _fail(ToolStatus.ERROR, f"no page store: {store_note or 'database unavailable'}", started)
    try:
        [vector] = await models.embed([query], kind="query")
        found = await store.similar_facts(
            vector, get_settings().aol_embed_model, timedelta(days=max_age_days), limit * OVERFETCH, before
        )
    except ModelError as exc:
        return _fail(ToolStatus.ERROR, f"model: {exc}", started)
    except StoreError as exc:
        return _fail(ToolStatus.ERROR, str(exc), started)

    now = datetime.now(UTC)
    facts: list[dict[str, Any]] = []
    seen: set[str] = set()
    below = 0
    for fact in found:
        if fact.similarity < MIN_SIMILARITY:
            below += 1
            continue
        key = " ".join(fact.statement.lower().split())
        if key in seen or len(facts) >= limit:
            continue  # the same statement from another run (the closest one is kept)
        seen.add(key)
        statement, signals = guard_for_agent(fact.statement, STATEMENT_CHARS)
        facts.append(
            {
                "id": fact.id,
                "statement": statement,
                "url": fact.url,
                "site": site_of(fact.url),
                "event_date": fact.event_date,
                "age_days": (now - fact.fetched_at).days,
                "similarity": round(fact.similarity, 3),
                "flagged": bool(signals or fact.injection_flags),
            }
        )
    data = {"facts": facts, "below_cutoff": below}
    return ToolResult(status=ToolStatus.OK, data=data, latency_ms=int((time.perf_counter() - started) * 1000))
