"""`check_coverage` tool: is one research angle finished?

    1. read the angle's saved facts from the store (statement, site, date); an angle with none is `empty`
       without a model call
    2. ask the decision model (Jev) in one `decide` call:
       - `coverage`: a Choice — answered / thin / conflicting / empty — against the angle's done-when test
       - one yes/no per key question: "do these facts answer it?"
       Jev answers it is unsure of are asked again of the text model, inside `decide`
    3. code keeps the two consistent: an angle is `answered` only when every key question is; otherwise it is
       `thin`, and the unanswered key questions come back as `open_questions` for the one gap round

Facts were written from page text, so the state given to the model is untrusted (`decide` treats it so) and
each statement goes through `guard_for_agent` first. The model sees statements and sites, never pages.
"""

import time
from typing import Any
from urllib.parse import urlsplit

from aol.harness.models import Choice, ModelError, Models, Noul
from aol.mcp_server.contracts import ToolResult, ToolStatus
from aol.mcp_server.store import PageStore, StoredFact, StoreError
from aol.mcp_server.untrusted import guard_for_agent

MAX_FACTS_SHOWN = 40  # most recent last; an angle rarely has more
STATEMENT_CHARS = 300
MAX_KEY_QUESTIONS = 5
MAX_TEXT_CHARS = 1000  # objective, done-when, each key question

COVERAGE = Choice(
    "The text shows one research task (objective, done-when test, key questions) and the facts found for it, "
    "each with the website it came from. Judge the facts only: is the task finished?",
    {
        "answered": "Finished: the facts meet the done-when test.",
        "thin": "Not finished: some facts are relevant, but the done-when test is not met (something is "
        "missing, or it rests on too few sources).",
        "conflicting": "Not finished: the facts disagree about something the done-when test depends on.",
        "empty": "Not finished: none of the facts are about this task.",
    },
)


def key_question_check(question: str) -> Noul:
    """One yes/no: do the facts answer this key question? The question text is ours (from the plan)."""
    return Noul(
        f"The text shows one research task and the facts found for it. Do these facts answer this question: "
        f"{question!r}? A clear 'no public record found' backed by the facts counts as an answer.",
        true="Yes: one or more facts answer it.",
        false="No: none of the facts answer it, or they only touch on it.",
    )


def _site(url: str) -> str:
    host = urlsplit(url).hostname or url
    return host.removeprefix("www.")


def coverage_state(objective: str, done_when: str, key_questions: list[str], facts: list[StoredFact]) -> str:
    """The text Jev judges: the task, then the facts as `n. statement (site, date)`."""
    lines = [
        f"Objective: {objective}",
        f"Done when: {done_when}",
        "Key questions:",
        *(f"- {q}" for q in key_questions),
        "",
        f"Facts found ({len(facts)}):",
    ]
    for n, fact in enumerate(facts[-MAX_FACTS_SHOWN:], start=1):
        statement = guard_for_agent(fact.statement, STATEMENT_CHARS)[0]
        when = f", {fact.event_date}" if fact.event_date else ""
        lines.append(f"{n}. {statement} ({_site(fact.url)}{when})")
    return "\n".join(lines)


def _fail(status: ToolStatus, error: str, started: float) -> ToolResult:
    return ToolResult(status=status, error=error, latency_ms=int((time.perf_counter() - started) * 1000))


def _clean(text: str) -> str:
    return " ".join(text.split())[:MAX_TEXT_CHARS]


async def check_coverage(
    store: PageStore | None,
    models: Models,
    objective: str,
    done_when: str,
    key_questions: list[str],
    fact_ids: list[str],
    store_note: str | None = None,
) -> ToolResult:
    """Rate one angle and list its unanswered key questions. Never raises."""
    started = time.perf_counter()
    objective, done_when = _clean(objective), _clean(done_when)
    questions = [_clean(q) for q in key_questions if q.strip()][:MAX_KEY_QUESTIONS]
    if not objective or not done_when or not questions:
        return _fail(ToolStatus.INVALID_INPUT, "objective, done_when and key_questions are required", started)
    if store is None:
        return _fail(ToolStatus.ERROR, f"no page store: {store_note or 'database unavailable'}", started)

    try:
        facts = await store.facts(list(dict.fromkeys(fact_ids)))
    except StoreError as exc:
        return _fail(ToolStatus.ERROR, str(exc), started)

    data: dict[str, Any] = {
        "coverage": "empty",
        "confidence": None,
        "by": "code",
        "open_questions": questions,
        "answered_questions": [],
        "facts_seen": len(facts),
        "facts_missing": len(set(fact_ids)) - len(facts),
    }
    if facts:
        asked: dict[str, Any] = {"coverage": COVERAGE}
        asked |= {f"q{n}": key_question_check(q) for n, q in enumerate(questions, start=1)}
        try:
            answers = await models.decide(coverage_state(objective, done_when, questions, facts), asked)
        except ModelError as exc:
            return _fail(ToolStatus.ERROR, f"model: {exc}", started)
        rating = answers.get("coverage")
        if rating is None or rating.value not in COVERAGE.choices:
            return _fail(ToolStatus.ERROR, "model: no coverage rating", started)
        answered = [q for n, q in enumerate(questions, start=1) if (a := answers.get(f"q{n}")) and a.yes]
        open_questions = [q for q in questions if q not in answered]
        coverage = rating.value
        if coverage == "answered" and open_questions:
            coverage = "thin"  # finished means every key question is answered
        data |= {
            "coverage": coverage,
            "confidence": rating.confidence,
            "by": rating.by,
            "open_questions": open_questions,
            "answered_questions": answered,
        }
    return ToolResult(status=ToolStatus.OK, data=data, latency_ms=int((time.perf_counter() - started) * 1000))
