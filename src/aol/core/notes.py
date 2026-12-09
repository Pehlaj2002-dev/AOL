"""Angle notes (PRD §3 step 7): each angle's facts become one short note, the writer's only input (FR9).

    1. the stage reads the angle's facts with the `read_facts` tool (statement, site, date)
    2. an angle with no facts gets a fixed note from code: no model call, every key question is a gap
    3. otherwise the text model (Qwen, prompts/angle_notes.md) writes takeaway, cited facts, inferences, gaps.
       It sees short labels (F1, F2, ...) instead of store ids: an 8B model copies those reliably
    4. code checks the answer:
       - labels the angle does not have are dropped; an inference left with no fact is dropped
       - no valid citation at all: the note cites every fact of the angle, and a flag says so
       - the coverage check's open key questions are always gaps, first, whatever the model wrote
       A model failure gives the fixed note plus the angle's facts, and a flag: the writer still has the
       evidence, only without a takeaway.

Fact statements were written from page text: they reach the model inside the untrusted fence.
"""

from pydantic import BaseModel, Field

from aol.core.job import AngleNote, AngleResult, NoteInference
from aol.core.state import SubAgentBrief
from aol.harness.models import ModelError, Models
from aol.harness.prompts import load_prompt

MAX_FACTS_SHOWN = 40
MAX_INFERENCES = 3
MAX_GAPS = 6


class InferenceDraft(BaseModel):
    text: str
    from_: list[str] = Field(default_factory=list, alias="from")


class NoteDraft(BaseModel):
    """The model's answer, before code checks it."""

    takeaway: str = ""
    facts: list[str] = Field(default_factory=list)
    inferences: list[InferenceDraft] = Field(default_factory=list)
    gaps: list[str] = Field(default_factory=list)


def _key(text: str) -> str:
    return " ".join(text.lower().strip(" .?!").split())


def merge_gaps(open_questions: list[str], gaps: list[str]) -> list[str]:
    """Open key questions first, then the model's gaps that are not the same text; at most MAX_GAPS.
    A model gap must be a question: remarks about the facts ("not detailed in the provided facts") are
    dropped, since a reader cannot act on them."""
    out: list[str] = []
    seen: set[str] = set()
    questions = [g for g in gaps if g.strip().endswith("?")]
    for gap in [*open_questions, *questions]:
        key = _key(gap)
        if key and key not in seen:
            seen.add(key)
            out.append(gap.strip())
    return out[:MAX_GAPS]


def facts_block(facts: list[dict[str, str | None]]) -> str:
    """`F1. statement (site, date)`, one per line, as the model sees them."""
    lines = []
    for n, fact in enumerate(facts, start=1):
        when = f", {fact['event_date']}" if fact.get("event_date") else ""
        kind = f", {fact['source_kind']}" if fact.get("source_kind") else ""
        lines.append(f"F{n}. {fact['statement']} ({fact['site']}{kind}{when})")
    return "\n".join(lines)


def fixed_note(brief: SubAgentBrief, result: AngleResult, fact_ids: list[str]) -> AngleNote:
    """The note code writes when the model does not: no takeaway, the facts as they are, open questions."""
    open_questions = result.get("open_questions", brief.key_questions if not fact_ids else [])
    return AngleNote(
        angle_id=brief.id,
        title=brief.title,
        coverage=result["coverage"],
        takeaway="",
        fact_ids=fact_ids,
        inferences=[],
        gaps=merge_gaps(open_questions, []),
        by="code",
    )


def check_note(
    draft: NoteDraft, labels: dict[str, str], brief: SubAgentBrief, result: AngleResult
) -> tuple[AngleNote, list[str]]:
    """Turn the model's labels into store ids and apply the rules above. Returns the note and flags."""
    flags: list[str] = []

    def ids(cited: list[str]) -> list[str]:
        return list(dict.fromkeys(labels[c] for c in (x.strip().upper() for x in cited) if c in labels))

    cited_anywhere = [*draft.facts, *(label for i in draft.inferences for label in i.from_)]
    unknown = sorted({c for c in cited_anywhere if c.strip().upper() not in labels})
    if unknown:
        flags.append(f"angle notes: {brief.id}: dropped unknown fact labels {unknown}")
    fact_ids = ids(draft.facts)
    if not fact_ids:
        fact_ids = list(labels.values())
        flags.append(f"angle notes: {brief.id}: the note cited no known fact; citing all {len(fact_ids)}")
    inferences = [
        NoteInference(text=i.text.strip(), fact_ids=cited)
        for i in draft.inferences
        if i.text.strip() and (cited := ids(i.from_))
    ][:MAX_INFERENCES]
    note = AngleNote(
        angle_id=brief.id,
        title=brief.title,
        coverage=result["coverage"],
        takeaway=draft.takeaway.strip(),
        fact_ids=fact_ids,
        inferences=inferences,
        gaps=merge_gaps(result.get("open_questions", []), draft.gaps),
        by="model",
    )
    return note, flags


async def write_note(
    models: Models, brief: SubAgentBrief, result: AngleResult, facts: list[dict[str, str | None]]
) -> tuple[AngleNote, list[str]]:
    """One angle's note from its facts (as `read_facts` returns them). Never raises."""
    shown = facts[-MAX_FACTS_SHOWN:]
    if not shown:
        return fixed_note(brief, result, []), []
    labels = {f"F{n}": str(f["id"]) for n, f in enumerate(shown, start=1)}
    open_questions = result.get("open_questions", [])
    try:
        draft = await models.complete_json(
            load_prompt("angle_notes"),
            NoteDraft,
            values={
                "title": brief.title,
                "objective": brief.objective,
                "key_questions": "\n".join(f"  - {q}" for q in brief.key_questions),
                "done_when": brief.done_when,
                "coverage": result["coverage"],
                "open_questions": "\n".join(f"  - {q}" for q in open_questions) or "  (none)",
            },
            untrusted={"facts": facts_block(shown)},
        )
    except ModelError as exc:
        return fixed_note(brief, result, list(labels.values())), [f"angle notes: {brief.id}: {exc}"]
    return check_note(draft, labels, brief, result)
