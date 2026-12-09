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

import math
import re
from dataclasses import dataclass, field, replace
from typing import Any, Literal

from pydantic import BaseModel, Field

from aol.core.job import AngleNote
from aol.core.state import ReportFormat
from aol.harness.models import ModelError, Models
from aol.harness.prompts import load_prompt
from aol.mcp_server.tools.sources import WEAK_KINDS
from aol.mcp_server.tools.verify import numbers_in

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
    verified: bool = False  # the verify stage checked every sentence against its quotes
    removed: list[tuple[str, str]] = field(default_factory=list)  # (sentence, why) removed by verify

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
            "verified": self.verified,
            "removed": [{"text": t, "why": w} for t, w in self.removed],
        }

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> "ReportParts":
        """The parts `to_json` saved in the job state, to render again (e.g. in another format)."""

        def sentences(items: list[dict[str, Any]]) -> list[Sentence]:
            return [Sentence(text=str(i["text"]), fact_ids=[str(f) for f in i["fact_ids"]]) for i in items]

        return cls(
            title=str(data.get("title", "")),
            lead=sentences(data.get("lead", [])),
            findings=[(str(g["heading"]), sentences(g["sentences"])) for g in data.get("findings", [])],
            inferences=sentences(data.get("inferences", [])),
            recommendations=sentences(data.get("recommendations", [])),
            gaps=[str(g) for g in data.get("gaps", [])],
            assumptions=[str(a) for a in data.get("assumptions", [])],
            dropped=int(data.get("dropped", 0)),
            by="code" if data.get("by") == "code" else "model",
            verified=bool(data.get("verified", False)),
            removed=[(str(r["text"]), str(r["why"])) for r in data.get("removed", [])],
        )

    def fact_ids(self) -> list[str]:
        """Every fact cited anywhere in the report, in order, without repeats."""
        groups = [self.lead, *(s for _, s in self.findings), self.inferences, self.recommendations]
        return list(dict.fromkeys(f for group in groups for sentence in group for f in sentence.fact_ids))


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
                kind = f", {fact['source_kind']}" if fact.get("source_kind") else ""
                lines.append(f"- {label_of[fact_id]}. {fact['statement']} ({fact['site']}{kind}{when})")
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

    lead = keep(draft.lead)
    in_lead = {_norm(s.text) for s in lead}
    findings = [
        (g.heading.strip(), kept)
        for g in draft.findings
        if (
            kept := [s for s in keep(g.sentences) if _norm(s.text) not in in_lead]
        )  # the lead says it already
    ]
    inferences, restated = split_inferences(keep(draft.inferences))
    if restated:
        findings.append((OTHER_FINDINGS, restated))  # checked as facts by verify, like any finding
    parts = ReportParts(
        title=draft.title.strip() or "Research report",
        lead=lead,
        findings=findings,
        inferences=inferences,
        recommendations=keep(
            [r for r in draft.recommendations if not GENERIC_ADVICE.search(r)], need_citation=False
        ),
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


OTHER_FINDINGS = "Other findings"
MIN_INFERENCE_FACTS = 2  # an inference combines facts; one citation means it restates one fact


def _norm(text: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", text.lower()))


def weak_only(sentence: Sentence, facts: dict[str, dict[str, Any]]) -> bool:
    """True when every source behind the sentence is labelled a weak kind (unlabelled ones count as not
    weak: a missing label is no evidence against a source)."""
    kinds = [facts[i].get("source_kind") for i in sentence.fact_ids if i in facts]
    return bool(kinds) and all(k in WEAK_KINDS for k in kinds)


def move_weak_lead(parts: ReportParts, facts: dict[str, dict[str, Any]]) -> ReportParts:
    """The lead is what a reader takes away: a sentence resting only on weak sources moves to the findings."""
    weak = [s for s in parts.lead if weak_only(s, facts)]
    if not weak:
        return parts
    findings = [*parts.findings, (OTHER_FINDINGS, weak)]
    return replace(parts, lead=[s for s in parts.lead if s not in weak], findings=findings)


# A finding that repeats an earlier sentence in other words. Meaning alone cannot tell: "the free tier gives
# 1,000 credits" vs "... 4,000 credits" scores 0.93, a real repeat with other wording 0.81 (measured Dec 9 on
# qwen3-embedding:0.6b). So a repeat must keep the same numbers, and be very close in meaning, or cite the
# same facts and be fairly close.
REPEAT_SIMILARITY = 0.9
SAME_FACTS_SIMILARITY = 0.75


def _cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    norm = math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b))
    return dot / norm if norm else 0.0


def is_repeat(new: Sentence, old: Sentence, similarity: float) -> bool:
    """True when `new` says what `old` already said (see REPEAT_SIMILARITY)."""
    if numbers_in(new.text) != numbers_in(old.text):
        return False
    same_facts = set(new.fact_ids) == set(old.fact_ids)
    return similarity >= REPEAT_SIMILARITY or (same_facts and similarity >= SAME_FACTS_SIMILARITY)


async def drop_repeats(parts: ReportParts, models: Models) -> ReportParts:
    """Drop finding sentences that repeat the lead or an earlier finding; empty groups go too. If the
    embedding model is down, the parts come back unchanged."""
    findings = [s for _, group in parts.findings for s in group]
    if not findings:
        return parts
    try:
        vectors = await models.embed([s.text for s in [*parts.lead, *findings]], kind="document")
    except ModelError:
        return parts
    seen = list(zip(parts.lead, vectors, strict=False))
    repeats: set[int] = set()
    for n, (sentence, vector) in enumerate(zip(findings, vectors[len(parts.lead) :], strict=True)):
        if any(is_repeat(sentence, old, _cosine(vector, v)) for old, v in seen):
            repeats.add(n)
        else:
            seen.append((sentence, vector))
    if not repeats:
        return parts
    kept: list[tuple[str, list[Sentence]]] = []
    n = 0
    for heading, group in parts.findings:
        left = [s for i, s in enumerate(group, start=n) if i not in repeats]
        n += len(group)
        if left:
            kept.append((heading, left))
    return replace(parts, findings=kept)


def split_inferences(sentences: list[Sentence]) -> tuple[list[Sentence], list[Sentence]]:
    """(real inferences, restated facts): a sentence citing fewer than MIN_INFERENCE_FACTS distinct facts
    is a fact, not an inference, so it moves to the findings."""
    real = [s for s in sentences if len(set(s.fact_ids)) >= MIN_INFERENCE_FACTS]
    return real, [s for s in sentences if len(set(s.fact_ids)) < MIN_INFERENCE_FACTS]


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


# "do more research" is not a next step for the reader's goal (Pakistan-China report, Dec 9)
GENERIC_ADVICE = re.compile(r"\b(further|more|additional) (research|analysis|investigation|study)\b", re.I)

SentenceKind = Literal["fact", "inference"]
REMOVED_WHY = {
    "no_citation": "its sources could not be found",
    "number_not_in_quotes": "a number is not in its sources",
    "not_supported": "its sources do not say this",
    "off_topic": "not about the report's subject",
}


def checked_sentences(parts: ReportParts) -> dict[str, tuple[Sentence, SentenceKind]]:
    """The sentences the verify stage checks, by id: lead and findings as facts, then inferences.
    Recommendations are advice, not claims, and are not checked."""
    out: dict[str, tuple[Sentence, SentenceKind]] = {}
    for n, sentence in enumerate(parts.lead):
        out[f"lead-{n}"] = (sentence, "fact")
    for g, (_, sentences) in enumerate(parts.findings):
        for n, sentence in enumerate(sentences):
            out[f"finding-{g}-{n}"] = (sentence, "fact")
    for n, sentence in enumerate(parts.inferences):
        out[f"inference-{n}"] = (sentence, "inference")
    return out


def drop_sentences(
    parts: ReportParts,
    sentences: dict[str, tuple[Sentence, SentenceKind]],
    removed: set[str],
    verdicts: dict[str, dict[str, Any]],
) -> ReportParts:
    """The parts without the removed sentences (empty finding groups go too); each removal is listed."""
    gone = {id(sentences[i][0]) for i in removed if i in sentences}

    def keep(items: list[Sentence]) -> list[Sentence]:
        return [s for s in items if id(s) not in gone]

    listed = [
        (sentences[i][0].text, REMOVED_WHY.get(str(verdicts[i].get("verdict")), "not supported"))
        for i in sentences
        if i in removed
    ]
    findings = [(title, kept) for title, group in parts.findings if (kept := keep(group))]
    return replace(
        parts,
        lead=keep(parts.lead),
        findings=findings,
        inferences=keep(parts.inferences),
        removed=[*parts.removed, *listed],
    )


def source_list(
    parts: ReportParts, facts: dict[str, dict[str, Any]], sources: dict[str, int], markdown: bool
) -> str:
    """Each source, then the exact quotes from it that the report's sentences rest on (when known)."""
    cited = parts.fact_ids()
    quotes: dict[str, list[str]] = {}
    for fact_id in cited:
        fact = facts.get(fact_id)
        if fact and fact.get("quote") and fact["quote"] not in quotes.setdefault(fact["url"], []):
            quotes[fact["url"]].append(fact["quote"])
    site_of = {f["url"]: f["site"] for f in facts.values()}
    kind_of = {f["url"]: f.get("source_kind") for f in facts.values()}
    lines: list[str] = []
    for url, n in sources.items():
        kind = kind_of.get(url)
        site = f"{site_of.get(url, url)} ({kind.replace('_', ' ')})" if kind else site_of.get(url, url)
        lines.append(f"{n}. {site} — <{url}>" if markdown else f"[{n}] {site} — {url}")
        lines += [f'    - "{q}"' if markdown else f'      "{q}"' for q in quotes.get(url, [])]
    return "\n".join(lines)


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
        out.append(heading("Verified facts" if parts.verified else "Findings (not yet verified)", 2))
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
    if parts.removed:
        lines = [f"{text} ({why})" for text, why in parts.removed]
        out += [heading("Removed by verification", 2), bullets(lines)]
    if sources:
        out += [heading("Sources", 2), source_list(parts, facts, sources, markdown)]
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
    parts = await drop_repeats(move_weak_lead(parts, facts), models)
    return render(parts, facts, given.report_format), parts, flags
