"""The writer (PRD §3 step 8): angle notes in, the report out, every factual sentence cited (FR9).

    1. the stage reads every fact the notes cite with the `read_facts` tool, and labels them F1, F2, ...
    2. the text model (prompts/writer.md) answers in parts: title, lead, findings (heading + sentences),
       inferences, recommendations. Each sentence cites labels like [F3]
    3. code checks every sentence: unknown labels are removed; a lead, finding or inference sentence left with
       no citation is dropped and counted (a flag says how many). Recommendations may stand uncited: they
       are advice, not facts
    4. code adds what the model must not write: the "couldn't verify" list (every gap in the notes), the
       assumptions (a plan no person confirmed), and the sources
    5. code renders the report in the job's format: markdown ([1] linked to its page, headings) or plain text
       ([1] citations and a numbered source list). Sources are numbered by page, in order of first use

The checked parts are kept (`ReportParts`, with store fact ids per sentence) for the verify stage.
A model failure gives a report built from the notes' takeaways, and a flag: the job still ends with a report.
"""

import re
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import BaseModel, Field

from aol.core.job import AngleNote
from aol.core.state import ReportFormat
from aol.harness.models import ModelError, Models
from aol.harness.prompts import load_prompt

LABEL = re.compile(r"\[\s*(F\d+)\s*\]", re.IGNORECASE)
SPACE_BEFORE_PUNCT = re.compile(r"\s+([.,;:!?])")
MAX_FACTS = 80  # facts shown to the writer (~30 in a quick job); more would be cut at the input cap


class FindingGroup(BaseModel):
    heading: str = ""
    sentences: list[str] = Field(default_factory=list)


class ReportDraft(BaseModel):
    """The model's answer, before code checks it."""

    title: str = ""
    lead: list[str] = Field(default_factory=list)
    findings: list[FindingGroup] = Field(default_factory=list)
    inferences: list[str] = Field(default_factory=list)
    recommendations: list[str] = Field(default_factory=list)


@dataclass
class Sentence:
    text: str  # without its citation labels
    fact_ids: list[str]


@dataclass
class ReportParts:
    """The report after code checks, before rendering. Fact ids are store ids (for verify)."""

    title: str
    lead: list[Sentence] = field(default_factory=list)
    findings: list[tuple[str, list[Sentence]]] = field(default_factory=list)
    inferences: list[Sentence] = field(default_factory=list)
    recommendations: list[Sentence] = field(default_factory=list)
    gaps: list[str] = field(default_factory=list)
    assumptions: list[str] = field(default_factory=list)
    dropped: int = 0  # sentences removed for having no known citation
    by: Literal["model", "code"] = "model"

    def to_json(self) -> dict[str, Any]:
        def sentences(items: list[Sentence]) -> list[dict[str, Any]]:
            return [{"text": s.text, "fact_ids": s.fact_ids} for s in items]

        return {
            "title": self.title,
            "lead": sentences(self.lead),
            "findings": [{"heading": h, "sentences": sentences(s)} for h, s in self.findings],
            "inferences": sentences(self.inferences),
            "recommendations": sentences(self.recommendations),
            "gaps": self.gaps,
            "assumptions": self.assumptions,
            "dropped": self.dropped,
            "by": self.by,
        }


def cited_fact_ids(notes: dict[str, AngleNote]) -> list[str]:
    """Every fact the notes rest on, takeaway facts first, without repeats."""
    ids: list[str] = []
    for note in notes.values():
        ids += note["fact_ids"]
        ids += [i for inference in note["inferences"] for i in inference["fact_ids"]]
    return list(dict.fromkeys(ids))


def notes_block(notes: dict[str, AngleNote], facts: dict[str, dict[str, Any]], labels: dict[str, str]) -> str:
    """The notes as the writer sees them: per angle, takeaway, labelled facts, inferences with labels."""
    label_of = {fact_id: label for label, fact_id in labels.items()}

    def cite(ids: list[str]) -> str:
        return "".join(f"[{label_of[i]}]" for i in ids if i in label_of)

    parts = []
    for note in notes.values():
        lines = [f"## {note['title']}"]
        if note["takeaway"]:
            lines.append(f"Takeaway: {note['takeaway']}")
        shown = [i for i in dict.fromkeys(note["fact_ids"]) if i in label_of]
        if shown:
            lines.append("Facts:")
            for fact_id in shown:
                fact = facts[fact_id]
                when = f", {fact['event_date']}" if fact.get("event_date") else ""
                lines.append(f"- {label_of[fact_id]}. {fact['statement']} ({fact['site']}{when})")
        inferences = [(i["text"], cite(i["fact_ids"])) for i in note["inferences"]]
        if inferences:
            lines.append("Inferences:")
            lines += [f"- {text} {labels_text}" for text, labels_text in inferences]
        if not note["takeaway"] and not shown:
            lines.append("(nothing was found for this angle)")
        parts.append("\n".join(lines))
    return "\n\n".join(parts)


def check_sentence(text: str, labels: dict[str, str]) -> tuple[Sentence, list[str]]:
    """Split a sentence into its text and the store ids it cites. Returns the sentence and unknown labels."""
    found = [m.upper() for m in LABEL.findall(text)]
    unknown = [label for label in found if label not in labels]
    ids = list(dict.fromkeys(labels[label] for label in found if label in labels))
    clean = SPACE_BEFORE_PUNCT.sub(r"\1", " ".join(LABEL.sub("", text).split()))
    return Sentence(text=clean, fact_ids=ids), unknown


def check_draft(
    draft: ReportDraft, labels: dict[str, str], gaps: list[str], assumptions: list[str]
) -> tuple[ReportParts, list[str]]:
    """Apply the rules in the module docstring. Returns the checked parts and flags."""
    unknown: set[str] = set()
    dropped = 0

    def keep(sentences: list[str], need_citation: bool = True) -> list[Sentence]:
        nonlocal dropped
        kept = []
        for raw in sentences:
            sentence, bad = check_sentence(raw, labels)
            unknown.update(bad)
            if not sentence.text:
                continue
            if need_citation and not sentence.fact_ids:
                dropped += 1
                continue
            kept.append(sentence)
        return kept

    findings = [(g.heading.strip(), kept) for g in draft.findings if (kept := keep(g.sentences))]
    parts = ReportParts(
        title=draft.title.strip() or "Research report",
        lead=keep(draft.lead),
        findings=findings,
        inferences=keep(draft.inferences),
        recommendations=keep(draft.recommendations, need_citation=False),
        gaps=gaps,
        assumptions=assumptions,
    )
    parts.dropped = dropped
    flags = []
    if unknown:
        flags.append(f"writer: removed unknown fact labels {sorted(unknown)}")
    if dropped:
        flags.append(f"writer: dropped {dropped} sentence(s) with no known citation")
    if not parts.lead and not parts.findings:
        flags.append("writer: no cited finding survived the checks")
    return parts, flags


def note_gaps(notes: dict[str, AngleNote]) -> list[str]:
    """Every gap in the notes, as `angle title: gap`."""
    return [f"{note['title']}: {gap}" for note in notes.values() for gap in note["gaps"]]


def fallback_parts(notes: dict[str, AngleNote], gaps: list[str], assumptions: list[str]) -> ReportParts:
    """The report code builds when the writer model fails: each angle's takeaway, citing the note's facts."""
    findings = [
        (note["title"], [Sentence(text=note["takeaway"], fact_ids=note["fact_ids"])])
        for note in notes.values()
        if note["takeaway"] and note["fact_ids"]
    ]
    return ReportParts(
        title="Research notes (the writer did not run)",
        findings=findings,
        gaps=gaps,
        assumptions=assumptions,
        by="code",
    )


def render(parts: ReportParts, facts: dict[str, dict[str, Any]], report_format: ReportFormat) -> str:
    """The report as markdown or plain text, with sources numbered by page in order of first citation."""
    markdown = report_format == "markdown"
    sources: dict[str, int] = {}  # url -> number

    def cite(sentence: Sentence) -> str:
        numbers: list[int] = []
        for fact_id in sentence.fact_ids:
            fact = facts.get(fact_id)
            if fact is None:
                continue
            n = sources.setdefault(fact["url"], len(sources) + 1)
            if n not in numbers:
                numbers.append(n)
        if markdown:
            urls = {n: url for url, n in sources.items()}
            marks = "".join(rf"[\[{n}\]]({urls[n]})" for n in numbers)  # shows as [1][2], not 12
        else:
            marks = "".join(f"[{n}]" for n in numbers)
        return f"{sentence.text} {marks}".rstrip()

    def heading(text: str, level: int) -> str:
        return f"{'#' * level} {text}" if markdown else (text.upper() if level == 1 else text)

    def bullets(lines: list[str]) -> str:
        return "\n".join(f"- {line}" for line in lines)

    out = [heading(parts.title, 1)]
    if parts.lead:
        out.append(" ".join(cite(s) for s in parts.lead))
    if parts.findings:
        out.append(heading("Verified facts", 2))
        for title, sentences in parts.findings:
            if title:
                out.append(heading(title, 3))
            out.append(" ".join(cite(s) for s in sentences))
    if parts.inferences:
        out += [heading("Inferences", 2), bullets([cite(s) for s in parts.inferences])]
    if parts.recommendations:
        out += [heading("Recommendations", 2), bullets([cite(s) for s in parts.recommendations])]
    if parts.gaps:
        out += [heading("Couldn't verify", 2), bullets(parts.gaps)]
    if parts.assumptions:
        out += [heading("Assumptions", 2), bullets(parts.assumptions)]
    if sources:
        site_of = {f["url"]: f["site"] for f in facts.values()}
        lines = [
            f"{n}. {site_of.get(url, url)} — <{url}>"
            if markdown
            else f"[{n}] {site_of.get(url, url)} — {url}"
            for url, n in sources.items()
        ]
        out += [heading("Sources", 2), "\n".join(lines)]
    return "\n\n".join(out) + "\n"


@dataclass
class WriterInput:
    goal: str
    subject: str
    synthesis_questions: list[str]
    assumptions: list[str]  # shown in the report: empty when a person confirmed the plan
    notes: dict[str, AngleNote]
    facts: list[dict[str, Any]]  # as `read_facts` returns them
    report_format: ReportFormat
    max_output_tokens: int


async def write_report(models: Models, given: WriterInput) -> tuple[str, ReportParts, list[str]]:
    """The rendered report, its checked parts and flags. Never raises."""
    facts = {str(f["id"]): f for f in given.facts[:MAX_FACTS]}
    labels = {f"F{n}": fact_id for n, fact_id in enumerate(facts, start=1)}
    gaps = note_gaps(given.notes)
    flags: list[str] = []
    if not facts:
        parts = fallback_parts(given.notes, gaps, given.assumptions)
        parts.title = "No verified facts were found"
        flags.append("writer: no facts to write from")
        return render(parts, facts, given.report_format), parts, flags
    try:
        draft = await models.complete_json(
            load_prompt("writer"),
            ReportDraft,
            values={
                "goal": given.goal,
                "subject": given.subject,
                "synthesis_questions": "; ".join(given.synthesis_questions) or "(none)",
            },
            untrusted={"notes": notes_block(given.notes, facts, labels)},
            max_output_tokens=given.max_output_tokens,
        )
    except ModelError as exc:
        parts = fallback_parts(given.notes, gaps, given.assumptions)
        return render(parts, facts, given.report_format), parts, [f"writer: {exc}"]
    parts, flags = check_draft(draft, labels, gaps, given.assumptions)
    return render(parts, facts, given.report_format), parts, flags
