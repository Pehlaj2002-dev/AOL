"""The fill-slots stage (PRD §3 step 1): what the request is about, before anyone plans.

    1. one quick web search on the question (through the tool registry, so it counts against the job's
       and the day's search limits) gives entity matches: the pages' titles and sites
    2. the text model (Qwen) reads the request and those matches (fenced: titles and snippets come from
       web pages) and fills the slots: subject, goal, time range, regions, output type, and whether the
       subject could mean several different things
       and a question for the user for everything it would otherwise have to assume
    3. the decision model (Jev) checks, on its own, whether the search results show what the user wrote;
       if not (or it is unsure) and nobody asked about the subject, code adds that question, with the
       user's own words as the default: the system asks rather than assumes
    4. the planner gets the slots and the matches (titles and sites only, never snippets) as context, and
       the questions go into the plan for the user's review

Nothing here fails a job: without tools or a model, or when either fails, the planner simply gets less
context, and a flag says why.
"""

import json
import re
from datetime import date
from typing import Any, Literal, Protocol, runtime_checkable
from urllib.parse import urlsplit

from pydantic import BaseModel, Field

from aol.core.state import JobRequest, UserQuestion
from aol.harness.models import Models, Noul
from aol.harness.prompts import load_prompt
from aol.mcp_server.contracts import ToolResult, ToolStatus, stops_job
from aol.mcp_server.untrusted import guard_for_agent

MATCHES = 5  # search results asked for
MAX_QUERY_CHARS = 300
TITLE_CHARS = 120
SNIPPET_CHARS = 300
MAX_QUESTIONS = 3  # the plan allows 3 questions for the user

SUBJECT_CHECK = Noul(
    "The text shows what a user asked for and web search results for it. Do the search results show the "
    "same thing the user asked about, with every name, version, number and place exactly as the user wrote "
    "it, and only one thing it could mean?",
    true="Yes: the results show exactly what the user wrote, and it can mean only one thing.",
    false="No: the results show something different, a different version or name, or several things.",
)


class Tools(Protocol):
    """What a stage needs to call tools: the harness's ToolRegistry, or a fake in tests."""

    async def call(self, name: str, args: dict[str, Any]) -> ToolResult: ...


@runtime_checkable
class HoldsReserve(Protocol):
    """Tools that keep part of the job's budget for the gap round (the ToolRegistry does)."""

    def release_reserve(self) -> None: ...


class Slots(BaseModel):
    """The model's reading of the request. The planner sees it as context, not as orders."""

    subject: str
    subject_as_written: str = Field(description="the subject in the user's own words, nothing added")
    subject_ambiguous: bool = False
    candidates: list[str] = Field(default_factory=list, max_length=5)
    goal: str
    goal_inferred: bool = True
    time_range: str | None = None
    regions: list[str] = Field(default_factory=list)
    output_type: Literal["report", "comparison", "brief", "digest"] = "report"
    questions: list[UserQuestion] = Field(default_factory=list, max_length=MAX_QUESTIONS)


def entity_matches(result: ToolResult) -> list[dict[str, str]]:
    """Title, site and a short snippet per search hit, made safe to show a model (rule 4)."""
    matches = []
    for hit in result.data.get("hits", [])[:MATCHES]:
        title, _ = guard_for_agent(str(hit.get("title", "")), TITLE_CHARS)
        snippet, _ = guard_for_agent(str(hit.get("snippet", "")), SNIPPET_CHARS)
        site = urlsplit(str(hit.get("url", ""))).netloc.removeprefix("www.")
        matches.append({"title": title, "site": site, "snippet": snippet})
    return matches


def matches_text(matches: list[dict[str, str]]) -> str:
    if not matches:
        return "(no search results)"
    return "\n".join(f"- {m['title']} ({m['site']}): {m['snippet']}" for m in matches)


class SearchesStopped(Exception):
    """No search will work for the rest of the job (the daily search limit): research cannot run."""


async def search_matches(tools: Tools, question: str) -> tuple[list[dict[str, str]], str | None]:
    """One quick search on the question. Returns (matches, a flag when the search did not work).
    Raises SearchesStopped when the daily search limit refused it."""
    result = await tools.call("search", {"query": question[:MAX_QUERY_CHARS], "max_results": MATCHES})
    if stops_job(result):
        raise SearchesStopped(result.error or "search refused")
    if result.status is not ToolStatus.OK:
        return [], f"fill_slots: entity search {result.status.value}: {result.error}"
    return entity_matches(result), None


async def read_slots(
    models: Models, request: JobRequest, matches: list[dict[str, str]], today: date
) -> Slots:
    """Ask the text model to fill the slots, then keep only the scope the user gave. Raises ModelError."""
    slots = await models.complete_json(
        load_prompt("fill_slots"),
        Slots,
        values={
            "request": request.question,
            "context": json.dumps(request.context, ensure_ascii=False) if request.context else "(none)",
            "today": today.isoformat(),
            "time_range": request.time_range or "(not set)",
            "region": request.region or "(not set)",
        },
        untrusted={"entity_matches": matches_text(matches)},
    )
    return grounded(slots, request)


# Words that say the user asked about a time. Without one (and no time_range set), the slots carry no time
# range: a guessed one narrows the research to what the model chose, not what the user asked.
TIME_WORDS = re.compile(
    r"\b(\d{4}|recent(ly)?|latest|last|past|current(ly)?|now|today|this (year|month|week)|since|ago|"
    r"upcoming)\b",
    re.IGNORECASE,
)
# A capitalised word that does not start a sentence: likely a name. The first word is skipped because
# requests start with verbs and question words ("Compare ...", "Research ...", "What ...").
SENTENCE_NAME = re.compile(r"(?<![.!?:]\s)(?<!^)\b[A-Z][\w&-]*[A-Za-z0-9]")


def _words(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", text.lower()))


def names_in(text: str) -> set[str]:
    """Words of likely names in `text`, lowercased, longer than 3 letters ("Research Norvale Mills" ->
    norvale, mills)."""
    return {w for name in SENTENCE_NAME.findall(text.strip()) for w in _words(name) if len(w) > 3}


def grounded(slots: Slots, request: JobRequest) -> Slots:
    """Keep only the scope the user gave (AGENTS: ask, do not assume):
    - regions: only those named in the request (its text, its region, its context)
    - time_range: only when the user set one or the request speaks about time
    - subject: if the model's subject drops a name the user wrote, the user's words are the subject."""
    said = " ".join([request.question, request.region or "", json.dumps(request.context, ensure_ascii=False)])
    said_words = _words(said)
    regions = [r for r in slots.regions if _words(r) and _words(r) <= said_words]
    time_range = slots.time_range if request.time_range or TIME_WORDS.search(request.question) else None
    subject = slots.subject
    named = names_in(request.question) & _words(slots.subject_as_written)  # names the user gave the subject
    if not named <= _words(slots.subject):
        subject = slots.subject_as_written
    return slots.model_copy(update={"regions": regions, "time_range": time_range, "subject": subject})


def subject_check_text(request: JobRequest, slots: Slots, matches: list[dict[str, str]]) -> str:
    return (
        f"The user asked: {request.question}\n"
        f"Subject, in the user's words: {slots.subject_as_written}\n\n"
        f"Search results:\n{matches_text(matches)}"
    )


def subject_question(slots: Slots) -> UserQuestion | None:
    """Asked when the subject is not certain. The default is what the user wrote, never our reading.
    None when there is nothing else to offer: every reading is the user's own words."""
    as_written = f"{slots.subject_as_written} (as I wrote it)"
    seen = {_key(slots.subject_as_written)}
    options = [as_written]
    for choice in [slots.subject, *slots.candidates]:
        if choice and _key(choice) not in seen and len(options) < 4:
            seen.add(_key(choice))
            options.append(choice)
    if len(options) < 2:
        return None
    return UserQuestion(
        question=f"What exactly do you mean by '{slots.subject_as_written}'?",
        why="The search results do not clearly show what you wrote",
        options=options,
        default=as_written,
    )


def _key(text: str) -> str:
    return " ".join(text.lower().split()).strip(" .")


async def check_subject(
    models: Models, request: JobRequest, slots: Slots, matches: list[dict[str, str]]
) -> Slots:
    """Jev's second opinion on the subject (an unsure Jev is asked again of Qwen, in `decide`). Unless it says
    yes, or the slots already ask about the subject, mark it ambiguous and add the question first.
    Raises ModelError."""
    text = subject_check_text(request, slots, matches)
    decision = (await models.decide(text, {"subject": SUBJECT_CHECK}))["subject"]
    if decision.yes:
        return slots
    asks_already = slots.subject_ambiguous and slots.questions
    if asks_already:
        return slots
    question = subject_question(slots)
    if question is None:
        return slots  # nothing to choose between: the plan uses the user's words
    questions = [question, *slots.questions][:MAX_QUESTIONS]
    return slots.model_copy(update={"subject_ambiguous": True, "questions": questions})


def merge_questions(plan: dict[str, Any], slots: dict[str, Any] | None) -> dict[str, Any]:
    """Put fill_slots' questions first in the plan's questions for the user (no repeats, at most 3)."""
    asked = [*(slots or {}).get("questions", []), *plan.get("questions_for_user", [])]
    seen: set[str] = set()
    merged = []
    for question in asked:
        key = " ".join(str(question["question"]).lower().split())
        if key not in seen:
            seen.add(key)
            merged.append(question)
    return {**plan, "questions_for_user": merged[:MAX_QUESTIONS]}


def planner_context(
    request: JobRequest, slots: dict[str, Any] | None, matches: list[dict[str, str]]
) -> dict[str, Any]:
    """What the planner sees as `context`: the user's own context, the slots, and the matches without
    their snippets (titles and sites are enough to tell entities apart)."""
    context: dict[str, Any] = dict(request.context)
    if slots:
        context["slots"] = slots
    # Matches are only for telling entities apart. When the subject is clear they only steer the plan
    # toward one search result's framing (seen Dec 9: angles copied from a result title), so leave them out.
    if matches and (slots is None or slots.get("subject_ambiguous")):
        context["entity_matches"] = [f"{m['title']} ({m['site']})" for m in matches]
    return context
