"""The writer: labels to sources, the code rules on each sentence, both formats, failures. Offline."""

from typing import Any

from aol.core.job import AngleNote, JobState
from aol.core.nodes import Stages, placeholder_plan
from aol.core.state import JobRequest
from aol.core.writer import (
    ReportDraft,
    WriterInput,
    check_draft,
    check_sentence,
    cited_fact_ids,
    notes_block,
    render,
    write_report,
)
from aol.harness.models import ModelUnavailable
from aol.mcp_server.contracts import ToolResult, ToolStatus
from tests.fake_model import FakeModels

FACTS = [
    {"id": "a", "statement": "Plans start at $30 a month.", "url": "https://tavily.com/pricing",
     "site": "tavily.com", "event_date": None, "flagged": False},
    {"id": "b", "statement": "The free tier has 1,000 credits.", "url": "https://tavily.com/pricing",
     "site": "tavily.com", "event_date": "2026-11", "flagged": False},
    {"id": "c", "statement": "Rate limit is 100 requests a minute.", "url": "https://docs.tavily.com/limits",
     "site": "docs.tavily.com", "event_date": None, "flagged": False},
]  # fmt: skip
FACTS_BY_ID = {f["id"]: f for f in FACTS}
LABELS = {"F1": "a", "F2": "b", "F3": "c"}


def note(angle_id: str, fact_ids: list[str], **changes: Any) -> AngleNote:
    base = AngleNote(
        angle_id=angle_id,
        title=angle_id.replace("_", " ").title(),
        coverage="answered",
        takeaway="Takeaway.",
        fact_ids=fact_ids,
        inferences=[],
        gaps=[],
        by="model",
    )
    return base | changes  # type: ignore[return-value]


NOTES = {
    "pricing": note("pricing", ["a", "b"], inferences=[{"text": "Cheap to start.", "fact_ids": ["a", "c"]}]),
    "limits": note("limits", ["c"], gaps=["Burst limits?"]),
}

DRAFT = {
    "title": "Tavily is cheap to start",
    "lead": ["Plans start at $30 [F1].", "The free tier has 1,000 credits [F2][F9]."],
    "findings": [
        {
            "heading": "Paid plans start low",
            "sentences": ["Plans start at $30 a month [F1].", "It is great."],
        },
        {"heading": "Uncited only", "sentences": ["Nothing cited here."]},
        {"heading": "Limits are per minute", "sentences": ["The limit is 100 a minute [f3]."]},
    ],
    "inferences": ["Small projects likely fit the free tier [F2][F3]."],
    "recommendations": ["Start on the free tier."],
}


def test_the_writer_cites_takeaway_facts_first_then_inference_facts() -> None:
    assert cited_fact_ids(NOTES) == ["a", "b", "c"]


def test_notes_block_labels_facts_and_inferences() -> None:
    block = notes_block(NOTES, FACTS_BY_ID, LABELS)
    assert "- F1. Plans start at $30 a month. (tavily.com)" in block
    assert "- F2. The free tier has 1,000 credits. (tavily.com, 2026-11)" in block
    assert "- Cheap to start. [F1][F3]" in block
    assert "## Limits" in block


def test_a_sentence_loses_its_labels_and_keeps_store_ids() -> None:
    sentence, unknown = check_sentence("Plans start at $30 [F1][f2] .", LABELS)
    assert sentence.text == "Plans start at $30."
    assert sentence.fact_ids == ["a", "b"]
    assert unknown == []
    _, unknown = check_sentence("x [F9]", LABELS)
    assert unknown == ["F9"]


def test_uncited_factual_sentences_are_dropped_and_counted() -> None:
    parts, flags = check_draft(ReportDraft.model_validate(DRAFT), LABELS, ["Limits: Burst limits?"], [])
    assert [s.text for s in parts.lead] == ["Plans start at $30.", "The free tier has 1,000 credits."]
    assert parts.lead[1].fact_ids == ["b"]  # F9 is unknown: removed, the sentence stays on F2
    assert [h for h, _ in parts.findings] == ["Paid plans start low", "Limits are per minute"]
    assert [s.text for s in parts.findings[0][1]] == ["Plans start at $30 a month."]
    assert parts.dropped == 2  # "It is great." and "Nothing cited here."
    assert [s.text for s in parts.recommendations] == ["Start on the free tier."]  # advice may stand uncited
    assert flags == [
        "writer: removed unknown fact labels ['F9']",
        "writer: dropped 2 sentence(s) with no known citation",
    ]


def test_markdown_links_each_source_once_and_numbers_by_first_use() -> None:
    parts, _ = check_draft(ReportDraft.model_validate(DRAFT), LABELS, ["Limits: Burst limits?"], ["No HITL"])
    report = render(parts, FACTS_BY_ID, "markdown")
    assert report.startswith("# Tavily is cheap to start\n")
    assert r"Plans start at $30. [\[1\]](https://tavily.com/pricing)" in report
    assert r"The limit is 100 a minute. [\[2\]](https://docs.tavily.com/limits)" in report
    assert (
        r"- Small projects likely fit the free tier. [\[1\]](https://tavily.com/pricing)[\[2\]](https://docs.tavily.com/limits)"
        in report
    )
    assert "## Couldn't verify\n\n- Limits: Burst limits?" in report
    assert "## Assumptions\n\n- No HITL" in report
    assert report.endswith(
        "## Sources\n\n1. tavily.com — <https://tavily.com/pricing>\n2. docs.tavily.com — <https://docs.tavily.com/limits>\n"
    )


def test_plain_text_has_no_markdown_and_lists_sources_by_number() -> None:
    parts, _ = check_draft(ReportDraft.model_validate(DRAFT), LABELS, [], [])
    report = render(parts, FACTS_BY_ID, "text")
    assert report.startswith("TAVILY IS CHEAP TO START\n")
    assert "#" not in report
    assert "](" not in report
    assert "Plans start at $30. [1]" in report
    assert "[2] docs.tavily.com — https://docs.tavily.com/limits" in report


def given(**changes: Any) -> WriterInput:
    base = WriterInput(
        goal="Know what Tavily costs",
        subject="Tavily API",
        synthesis_questions=["Is the free tier enough?"],
        assumptions=[],
        notes=NOTES,
        facts=FACTS,
        report_format="markdown",
        max_output_tokens=4000,
    )
    for key, value in changes.items():
        setattr(base, key, value)
    return base


async def test_the_model_sees_the_notes_only_inside_the_untrusted_fence() -> None:
    models = FakeModels({"writer": [DRAFT]})
    report, parts, _ = await write_report(models, given())
    name, values, untrusted = models.prompts[0]
    assert name == "writer"
    assert "Plans start at $30 a month." in untrusted["notes"]
    assert not any("Plans start" in v for v in values.values())
    assert values["synthesis_questions"] == "Is the free tier enough?"
    assert parts.by == "model"
    assert r"[\[1\]](https://tavily.com/pricing)" in report


async def test_a_model_failure_gives_a_report_from_the_takeaways_and_a_flag() -> None:
    models = FakeModels({"writer": [ModelUnavailable("Ollama is not running")]})
    report, parts, flags = await write_report(models, given())
    assert parts.by == "code"
    assert r"### Pricing" + "\n\n" + r"Takeaway. [\[1\]](https://tavily.com/pricing)" in report
    assert "- Limits: Burst limits?" in report
    assert flags == ["writer: Ollama is not running"]


async def test_no_facts_gives_a_report_of_gaps_without_a_model_call() -> None:
    models = FakeModels()
    report, _, flags = await write_report(models, given(facts=[]))
    assert models.prompts == []
    assert report.startswith("# No verified facts were found")
    assert "- Limits: Burst limits?" in report
    assert flags == ["writer: no facts to write from"]


# ---- the stage ----


class FactTools:
    def __init__(self, broken: bool = False) -> None:
        self.broken = broken
        self.calls: list[dict[str, Any]] = []

    async def call(self, name: str, args: dict[str, Any]) -> ToolResult:
        assert name == "read_facts"
        self.calls.append(args)
        if self.broken:
            return ToolResult(status=ToolStatus.ERROR, error="could not read facts")
        return ToolResult(status=ToolStatus.OK, data={"facts": FACTS, "missing": 0})


def state(report_format: str = "markdown", hitl: bool = False) -> JobState:
    request = JobRequest(question="What does Tavily cost?", report_format=report_format, human_in_loop=hitl)  # type: ignore[arg-type]
    plan = placeholder_plan(request, 1).model_dump(mode="json")
    plan["assumptions"] = ["ran on defaults"]
    return JobState(job_id="j", request=request.model_dump(mode="json"), plan=plan, notes=NOTES)


async def test_stage_reads_the_cited_facts_and_writes_in_the_requested_format() -> None:
    tools = FactTools()
    out = await Stages(models=FakeModels({"writer": [DRAFT]}), tools=tools).write(state("text"))
    assert tools.calls == [{"fact_ids": ["a", "b", "c"], "with_quotes": True}]
    assert out["report"].startswith("TAVILY IS CHEAP TO START")
    assert "ran on defaults" in out["report"]  # no person confirmed the plan
    assert out["report_parts"]["lead"][0] == {"text": "Plans start at $30.", "fact_ids": ["a"]}


async def test_stage_leaves_assumptions_out_when_a_person_confirmed_the_plan() -> None:
    out = await Stages(models=FakeModels({"writer": [DRAFT]}), tools=FactTools()).write(state(hitl=True))
    assert "Assumptions" not in out["report"]


async def test_stage_with_unreadable_facts_still_ends_with_a_report() -> None:
    out = await Stages(models=FakeModels(), tools=FactTools(broken=True)).write(state())
    assert out["report"].startswith("# No verified facts were found")
    assert out["flags"] == [
        "writer: facts unreadable: could not read facts",
        "writer: no facts to write from",
    ]


def test_saved_parts_render_again_in_the_other_format() -> None:
    from aol.core.writer import ReportParts, Sentence, render

    parts = ReportParts(
        title="Tavily pricing",
        lead=[Sentence("Plans start at $30 a month.", ["a"])],
        findings=[("Free tier", [Sentence("The free tier gives 1,000 credits.", ["b", "a"])])],
        recommendations=[Sentence("Start on the free tier.", [])],
        gaps=["Rate limits"],
    )
    again = ReportParts.from_json(parts.to_json())
    assert again == parts
    assert again.fact_ids() == ["a", "b"]
    facts = {
        "a": {"id": "a", "url": "https://tavily.com/pricing", "site": "tavily.com"},
        "b": {"id": "b", "url": "https://docs.tavily.com/credits", "site": "docs.tavily.com"},
    }
    text = render(again, facts, "text")
    assert text.startswith("TAVILY PRICING")
    assert "Plans start at $30 a month. [1]" in text
    assert "[1] tavily.com — https://tavily.com/pricing" in text
    assert "](https://" in render(again, facts, "markdown")


def test_an_inference_citing_one_fact_moves_to_the_findings() -> None:
    draft = ReportDraft.model_validate(
        {
            "title": "t",
            "lead": ["Plans start at $30 [F1]."],
            "findings": [{"heading": "Price", "sentences": ["The free tier gives 1,000 credits [F2]."]}],
            "inferences": ["About 1,000 searches a month are free [F2].", "Small teams likely fit [F1][F3]."],
        }
    )
    parts, _ = check_draft(draft, LABELS, [], [])
    assert [s.text for s in parts.inferences] == ["Small teams likely fit."]
    assert parts.findings[-1][0] == "Other findings"
    assert [s.text for s in parts.findings[-1][1]] == ["About 1,000 searches a month are free."]


def test_a_finding_the_lead_already_states_is_not_repeated() -> None:
    draft = ReportDraft.model_validate(
        {
            "title": "t",
            "lead": ["Plans start at $30 a month [F1]."],
            "findings": [
                {
                    "heading": "Price",
                    "sentences": ["Plans start at $30 a month [F1].", "Growth is $500 [F3]."],
                },
                {"heading": "Same", "sentences": ["plans start at $30 a month. [F1]"]},
            ],
        }
    )
    parts, _ = check_draft(draft, LABELS, [], [])
    assert [(h, [s.text for s in g]) for h, g in parts.findings] == [("Price", ["Growth is $500."])]


# ---- repeats ----


async def test_a_finding_that_repeats_the_lead_in_other_words_is_dropped() -> None:
    from aol.core.writer import ReportParts, Sentence, drop_repeats

    lead = Sentence("Founded in 1990, the museum has three floors.", ["a"])
    parts = ReportParts(
        title="t",
        lead=[lead],
        findings=[
            ("History", [Sentence("The museum was founded in 1990 and has three floors.", ["a"])]),
            ("Prices", [Sentence("Tickets cost 12 euros.", ["b"]), Sentence("Tickets cost 6 euros.", ["b"])]),
        ],
    )
    vectors = {lead.text: [1.0, 0.0], parts.findings[0][1][0].text: [0.95, 0.1],
               "Tickets cost 12 euros.": [0.0, 1.0], "Tickets cost 6 euros.": [0.0, 1.0]}  # fmt: skip

    class Fixed(FakeModels):
        async def embed(self, texts: list[str], kind: str = "document") -> list[list[float]]:
            return [vectors[t] for t in texts]

    kept = await drop_repeats(parts, Fixed())
    assert [h for h, _ in kept.findings] == ["Prices"]  # the repeat went, and its empty group with it
    assert len(kept.findings[0][1]) == 2  # same meaning, different numbers: both kept


def test_a_repeat_needs_the_same_numbers_and_close_meaning() -> None:
    from aol.core.writer import Sentence, is_repeat

    a, b = Sentence("Basic search costs 1 credit.", ["f"]), Sentence("A basic search uses 1 credit.", ["f"])
    assert is_repeat(b, a, 0.8)  # same facts, fairly close
    assert not is_repeat(b, Sentence(a.text, ["g"]), 0.8)  # other facts: needs 0.9
    assert not is_repeat(Sentence("The free tier gives 4,000 credits.", ["g"]),
                         Sentence("The free tier gives 1,000 credits.", ["f"]), 0.95)  # fmt: skip
