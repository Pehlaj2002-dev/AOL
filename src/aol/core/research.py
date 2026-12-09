"""The research loop (PRD §3 step 5): one sub-agent works one angle.

    round 0  the plan's starting queries are searched as they are (no model call)
    round n  the text model (Qwen) sees a compact view of the angle (prompts/subagent.md) and picks up to
             5 actions: new searches, and the NUMBERS of unread results to read (it never writes a URL,
             so a page cannot make it visit an address it invents: ADR 0007)
             code runs them through the tool registry; every page read is passed to extract_facts, so
             facts are only ever saved with a quote that code found in the page (rule 3)
    stop     the model says done, the angle's share of the budget is used, or two rounds in a row find
             nothing new (the loop guard). Code refuses "done" (or no actions) while the angle has no facts
             and unread results and pages are left: it reads the top results instead (`refuse_empty_stop`)

What the model sees (the context builder, `angle_view`): the brief, the queries already run, numbered
unread results (title, site, guarded snippet), pages read and how many facts each gave, the facts so far,
and the budget left. Never page text (rule 4); everything that came from the web is inside the fence.
"""

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, Field

from aol.config import get_settings
from aol.core.job import AngleResult, ResearchTask
from aol.core.slots import Tools
from aol.core.state import SubAgentBrief
from aol.harness.budget import Budget
from aol.harness.models import ModelError, Models
from aol.harness.prompts import load_prompt
from aol.mcp_server.contracts import ToolResult, ToolStatus, stops_job
from aol.mcp_server.untrusted import guard_for_agent

MAX_ACTIONS = 5  # tool calls per round (PRD: up to 5)
MAX_SEED_QUERIES = 2  # round 0
FORCED_READS = 2  # results read when the model wants to stop with no facts yet
STALL_ROUNDS = 2  # rounds in a row with nothing new -> stop
SHOWN_RESULTS = 12  # unread results shown to the model
SHOWN_FACTS = 15
SNIPPET_CHARS = 200
QUESTION_CHARS = 480  # extract_facts takes at most 500
KNOWN_FACTS = 25  # facts passed to extract_facts so it skips repeats
MEMORY_FACTS = 15  # facts recalled from memory at the start of round 1 (FR14)
MIN_REUSED_FACTS = 3  # an angle the planner marked reuse_memory skips research only with this many

Progress = Callable[[str], None]


class SourceLabel(BaseModel):
    """The model's judgement of one unread result. Code enforces the policy (a primary source gets read);
    the model decides what is primary for this subject, so nothing here names a site."""

    n: int
    kind: Literal["primary", "secondary", "off_topic"]


class AgentStep(BaseModel):
    """The model's choice for one round."""

    gap: str = ""
    sources: list[SourceLabel] = Field(default_factory=list, max_length=SHOWN_RESULTS)
    read: list[int] = Field(default_factory=list, max_length=MAX_ACTIONS)
    searches: list[str] = Field(default_factory=list, max_length=MAX_ACTIONS)
    done: bool = False
    why_done: str = ""


@dataclass
class Hit:
    n: int  # the number the model uses to pick it
    title: str
    url: str
    snippet: str
    snapshot_id: str | None  # the search provider already gave the full text (ADR 0006)


@dataclass
class AngleRun:
    """Everything one sub-agent has done so far, for the context and the result."""

    angle: SubAgentBrief
    budget: Budget
    queries: list[str] = field(default_factory=list)
    hits: list[Hit] = field(default_factory=list)
    read: dict[int, str] = field(default_factory=dict)  # hit number -> what happened
    facts: dict[str, str] = field(default_factory=dict)  # fact id -> statement
    recalled: int = 0  # how many of `facts` came from memory, not from pages read now
    rounds: int = 0
    stopped: str = ""
    searches_stopped: str = ""  # the daily search limit (or an unreadable usage log) refused a search
    flags: list[str] = field(default_factory=list)

    def unread(self) -> list[Hit]:
        return [h for h in self.hits if h.n not in self.read]

    def add_hits(self, result: ToolResult) -> int:
        """Keep new search results (by URL). Returns how many were new."""
        known = {h.url for h in self.hits}
        added = 0
        for hit in result.data.get("hits", []):
            url = str(hit.get("url", ""))
            if not url or url in known:
                continue
            title, _ = guard_for_agent(str(hit.get("title", "")), 120)
            snippet, _ = guard_for_agent(str(hit.get("snippet", "")), SNIPPET_CHARS)
            self.hits.append(Hit(len(self.hits) + 1, title, url, snippet, hit.get("snapshot_id")))
            known.add(url)
            added += 1
        return added


def site(url: str) -> str:
    return urlsplit(url).netloc.removeprefix("www.")


def _section(title: str, items: list[str]) -> list[str]:
    return [title, *(items or ["(none)"]), ""]


def angle_view(run: AngleRun) -> str:
    """The context builder: what the model sees of the angle's progress (all of it goes in the fence)."""
    by_n = {h.n: h for h in run.hits}
    unread = run.unread()[-SHOWN_RESULTS:]
    lines = [
        *_section("Queries already run:", [f"- {q}" for q in run.queries]),
        *_section(
            "Unread search results (choose by number):",
            [f"[{h.n}] {h.title} ({site(h.url)}): {h.snippet}" for h in unread],
        ),
        *_section(
            "Pages already read:",
            [f"- {by_n[n].title} ({site(by_n[n].url)}): {what}" for n, what in run.read.items()],
        ),
        *_section(
            f"Facts found so far ({len(run.facts)}):",
            [f"- {statement}" for statement in list(run.facts.values())[-SHOWN_FACTS:]],
        ),
    ]
    return "\n".join(lines).strip()


def refuse_empty_stop(run: AngleRun, step: AgentStep, has_facts: bool) -> AgentStep:
    """Policy: an angle may not stop with no facts while it can still read something. A stop (done, or
    nothing chosen) becomes a read of the top shown results the model did not mark off-topic. With nothing
    left to read, the stop stands: that is a real "nothing found"."""
    stopping = step.done or not (step.read or step.searches)
    if not stopping or has_facts or run.budget.remaining()["pages"] <= 0:
        return step
    off_topic = {label.n for label in step.sources if label.kind == "off_topic"}
    shown = run.unread()[-SHOWN_RESULTS:]
    picks = [h.n for h in shown if h.n not in off_topic][:FORCED_READS]
    if not picks:
        return step
    return step.model_copy(update={"done": False, "read": picks, "searches": []})


def extract_question(angle: SubAgentBrief) -> str:
    text = f"{angle.objective} Key questions: " + " ".join(angle.key_questions)
    return text[:QUESTION_CHARS]


class Researcher:
    """Runs one angle. `progress` gets one short line per round (the CLI prints it)."""

    def __init__(self, models: Models, tools: Tools, progress: Progress | None = None) -> None:
        self.models = models
        self.tools = tools
        self.progress = progress or (lambda line: None)
        self.started_at = ""

    async def run(self, task: ResearchTask) -> tuple[AngleResult, list[str]]:
        angle = SubAgentBrief.model_validate(task["angle"])
        # Round 1 shares what the job did not keep for the gap round (AOL_GAP_RESERVE); a gap round gets its
        # share again, capped by what the job has left.
        share = angle.budget_share
        if task["round"] == 1:
            share *= 1 - get_settings().aol_gap_reserve
        budget = Budget.for_depth(task["depth"], share)  # type: ignore[arg-type]
        # Rounds are cheap (one short model call); pages and searches are what cost. So every angle gets a
        # few rounds to use its pages, however small its share.
        budget.rounds = max(budget.rounds, get_settings().aol_min_angle_rounds)
        if "allowance" in task:  # split by the graph so the angles together never overrun the job
            budget.searches = task["allowance"]["searches"]
            budget.pages = task["allowance"]["pages"]
        run = AngleRun(angle=angle, budget=budget)
        self.started_at = task.get("started_at", "")
        if task["round"] == 1:
            await self._recall(run)
            if angle.reuse_memory and run.recalled >= MIN_REUSED_FACTS:
                run.stopped = "reused from memory"
            else:
                seeds = min(MAX_SEED_QUERIES, budget.remaining()["searches"])
                await self._search(run, angle.search_hints.queries[:seeds])
                self._say(run, f"started: {len(run.queries)} searches, {len(run.hits)} results")
        stalls = 0
        while not run.stopped:
            if run.searches_stopped and not run.unread():  # results already found can still be read
                run.stopped = f"searches stopped: {run.searches_stopped}"
                break
            if budget.remaining()["rounds"] <= 0:
                run.stopped = "round budget used"
                break
            before = (len(run.hits), len(run.facts))
            step = await self._step(run, task)
            if step is None:
                break
            budget.used_rounds += 1
            run.rounds += 1
            has_facts = bool(run.facts or task.get("previous_fact_ids"))
            checked = refuse_empty_stop(run, step, has_facts)
            if checked is not step:
                why = step.why_done or "no actions"
                self._say(run, f"stop refused (no facts yet: {why[:60]}); reading {checked.read}")
                step = checked
            if step.done or not (step.read or step.searches):
                run.stopped = f"done: {step.why_done}" if step.done else "no more actions"
                break
            await self._act(run, step)
            new_hits, new_facts = len(run.hits) - before[0], len(run.facts) - before[1]
            self._say(run, f"round {run.rounds}: {step.gap[:80]} → +{new_hits} results, +{new_facts} facts")
            stalls = stalls + 1 if new_hits == 0 and new_facts == 0 else 0
            if stalls >= STALL_ROUNDS:
                run.stopped = f"nothing new in {STALL_ROUNDS} rounds"
        fact_ids = [*task.get("previous_fact_ids", []), *run.facts]
        pages_read = sum(1 for what in run.read.values() if what.endswith("fact(s)"))
        if not fact_ids and run.stopped.startswith(("done", "no more actions")):
            run.stopped = f"nothing found to read ({run.stopped})"
        from_memory = f"{run.recalled} facts from memory, " if run.recalled else ""
        summary = (
            f"{from_memory}{len(run.facts) - run.recalled} new facts from {pages_read} pages read, "
            f"{len(run.queries)} searches, {run.rounds} rounds; stopped: {run.stopped or 'budget'}"
        )
        self._say(run, summary)
        result = AngleResult(
            angle_id=angle.id, round=task["round"], coverage="pending", fact_ids=fact_ids, summary=summary
        )
        if run.searches_stopped:
            result["searches_stopped"] = run.searches_stopped
        return result, run.flags

    async def _recall(self, run: AngleRun) -> None:
        """Memory (FR14): facts saved by earlier jobs, close to this angle and fresh enough for it, are
        counted as already found. The sub-agent sees them, so it can read less or stop sooner."""
        angle = run.angle
        query = " ".join([angle.objective, *angle.key_questions])
        args: dict[str, Any] = {"query": query, "max_age_days": angle.freshness_days, "limit": MEMORY_FACTS}
        if self.started_at:
            args["saved_before"] = self.started_at  # this job's own facts are not memory
        result = await self.tools.call("memory_lookup", args)
        if result.status is not ToolStatus.OK:
            run.flags.append(f"research {angle.id}: memory skipped: {result.error or result.status.value}")
            return
        facts = result.data.get("facts", [])
        for fact in facts:
            run.facts[str(fact["id"])] = str(fact["statement"])
        run.recalled = len(run.facts)
        if facts:
            newest = min(int(f.get("age_days", 0)) for f in facts)
            window = angle.freshness_days
            self._say(run, f"memory: {len(facts)} facts (newest {newest} days old, window {window} days)")

    def _say(self, run: AngleRun, line: str) -> None:
        self.progress(f"{run.angle.id}: {line}")

    async def _step(self, run: AngleRun, task: ResearchTask) -> AgentStep | None:
        gap = ""
        if task["round"] > 1:
            still_open = task.get("open_questions", [])
            open_line = (
                " Key questions still unanswered: " + " | ".join(still_open) + "." if still_open else ""
            )
            gap = (
                f"\nThis is the one extra round for this angle. Coverage so far was rated "
                f"'{task['gap']}': {task.get('previous_summary', '')}.{open_line} Look only for what is "
                "missing.\n"
            )
        remaining = run.budget.remaining()
        budget_line = (
            f"{remaining['rounds']} rounds, {remaining['pages']} pages, {remaining['searches']} searches"
        )
        if remaining["rounds"] <= 1:
            budget_line += ". LAST round: choose results to read; new searches would never be read"
        try:
            return await self.models.complete_json(
                load_prompt("subagent"),
                AgentStep,
                values={
                    "brief": run.angle.model_dump_json(indent=1, exclude={"budget_share", "reuse_memory"}),
                    "goal": task.get("goal", ""),
                    "gap": gap,
                    "max_actions": str(MAX_ACTIONS),
                    "budget": budget_line,
                },
                untrusted={"state": angle_view(run)},
            )
        except ModelError as exc:
            run.stopped = "model error"
            run.flags.append(f"research {run.angle.id}: {exc}")
            return None

    async def _act(self, run: AngleRun, step: AgentStep) -> None:
        """Run the round's reads and searches in parallel, within the angle's budget."""
        left = run.budget.remaining()
        unread = {h.n: h for h in run.unread()}
        labels = {label.n: label.kind for label in step.sources if label.n in unread}
        for n, kind in labels.items():
            if kind == "off_topic" and n not in step.read:
                run.read[n] = "skipped: off topic"  # drops out of the unread list
        chosen = list(dict.fromkeys(n for n in step.read if n in unread))
        primary = [n for n, kind in labels.items() if kind == "primary"]
        if primary and not any(labels.get(n) == "primary" for n in chosen):
            chosen.insert(0, primary[0])  # policy: when a primary source is listed, read one
        picks = [unread[n] for n in chosen][: min(MAX_ACTIONS, left["pages"])]
        searches: list[str] = []
        if left["rounds"] > 0:  # after the last round nothing would read the new results
            seen = {q.lower() for q in run.queries}
            fresh = [q.strip() for q in step.searches if q.strip() and q.strip().lower() not in seen]
            searches = fresh[: min(MAX_ACTIONS - len(picks), left["searches"])]
        await asyncio.gather(self._read(run, picks), self._search(run, searches))

    async def _search(self, run: AngleRun, queries: list[str]) -> None:
        async def one(query: str) -> None:
            run.queries.append(query)
            run.budget.used_searches += 1
            result = await self.tools.call("search", {"query": query, "max_results": 6})
            if result.status is ToolStatus.OK:
                run.add_hits(result)
            elif stops_job(result) and not run.searches_stopped:
                run.searches_stopped = result.error or "search refused"

        await asyncio.gather(*(one(q) for q in queries))

    async def _read(self, run: AngleRun, picks: list[Hit]) -> None:
        """Fetch the picked results (or use the provider's saved text), then extract facts from each."""
        if not picks:
            return
        run.budget.used_pages += len(picks)
        snapshot: dict[int, str] = {h.n: h.snapshot_id for h in picks if h.snapshot_id}
        to_fetch = [h for h in picks if h.n not in snapshot]
        if to_fetch:
            fetched = await self.tools.call("fetch", {"urls": [h.url for h in to_fetch]})
            pages = {str(p.get("url")): p for p in fetched.data.get("pages", [])}
            for skip in fetched.data.get("skipped", []):
                pages.setdefault(str(skip.get("url")), {"status": "skipped", "detail": skip.get("reason")})
            for hit in to_fetch:
                page = pages.get(hit.url, {"status": fetched.status.value, "detail": fetched.error})
                if page.get("status") == "ok" and page.get("snapshot_id"):
                    snapshot[hit.n] = str(page["snapshot_id"])
                else:
                    run.read[hit.n] = f"not read ({page.get('status')}: {page.get('detail') or ''})"[:120]
        # One page after another, so each extraction knows the facts the last one found and skips repeats.
        # This costs no time: the local model answers one call at a time anyway.
        question = extract_question(run.angle)
        for n, snapshot_id in snapshot.items():
            known = list(run.facts.values())[-KNOWN_FACTS:]
            args: dict[str, Any] = {"snapshot_id": snapshot_id, "question": question, "known": known}
            result = await self.tools.call("extract_facts", args)
            if result.status is not ToolStatus.OK:
                run.read[n] = f"read, but facts failed ({result.status.value})"
                continue
            facts = result.data.get("facts", [])
            for fact in facts:
                run.facts[str(fact["id"])] = str(fact["fact"])
            run.read[n] = f"{len(facts)} new fact(s)"
