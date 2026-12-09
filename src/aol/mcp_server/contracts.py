"""Tool contracts shared by the MCP server and the harness. Every tool returns ToolResult."""

from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field


class ToolStatus(StrEnum):
    OK = "ok"
    NEEDS_RENDER = "needs_render"
    BLOCKED = "blocked"
    ROBOTS_DISALLOWED = "robots_disallowed"
    UNSUPPORTED_CONTENT = "unsupported_content"
    INVALID_INPUT = "invalid_input"
    REFUSED = "refused"  # stopped by a per-job rule in the harness (budget, repeat, unknown URL); never sent
    ERROR = "error"


class ToolResult(BaseModel):
    """The one response shape for every tool. Tools never raise to the agent."""

    status: ToolStatus
    data: dict[str, Any] = Field(default_factory=dict)
    cost_usd: float = 0.0
    latency_ms: int = 0
    error: str | None = None


STOPS_JOB = "stops_job"  # in a refusal's data: no search will work for the rest of the job (daily limit)


def stops_job(result: ToolResult) -> bool:
    """True for a refusal that no later call in this job can get past (the daily search limit)."""
    return result.status is ToolStatus.REFUSED and bool(result.data.get(STOPS_JOB))


class SearchHit(BaseModel):
    title: str
    url: str
    snapshot_id: str | None = Field(default=None, description="Saved page_text snapshot (provider_extract)")
    snippet: str = Field(description="Use only to decide what to fetch. Never quote it.")
    score: float | None = None
    published: str | None = None
    page_text: str | None = Field(
        default=None,
        description=(
            "Full page text from the search provider (ADR 0006). UNTRUSTED: never put it in an agent's "
            "context (AGENTS.md rule 4). Kept for storage as a provider_extract snapshot "
            "and for extract_facts."
        ),
    )
    injection_flags: list[str] = Field(
        default_factory=list,
        description="Prompt-injection patterns found in this page's text (ADR 0007); empty if none",
    )


class PagePreview(BaseModel):
    url: str
    status: ToolStatus
    snapshot_id: str | None = None
    title: str | None = None
    preview: str | None = Field(default=None, description="First ~150 words of clean text")
    links: list[str] = Field(default_factory=list)
    final_url: str | None = Field(default=None, description="Where the page was read from, if redirected")
    detail: str | None = Field(default=None, description="Why the page has this status, in plain words")
    from_cache: bool = Field(default=False, description="Served from the 7-day page cache, no request sent")
    injection_flags: list[str] = Field(
        default_factory=list,
        description="Prompt-injection patterns found in this page's text (ADR 0007); empty if none",
    )


class ExtractedFact(BaseModel):
    fact: str
    quote: str
    event_date: str | None = None
