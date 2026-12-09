"""The research loop: seed searches, picking results by number, facts via extract_facts, the loop guard,
budgets and the gap round. Offline: scripted tools and FakeModels."""

from typing import Any

import pytest
from langgraph.types import Interrupt

from aol.cli import jobs as cli_jobs
from aol.core.job import ResearchTask
from aol.core.nodes import Stages
from aol.core.research import AngleRun, Researcher, angle_view
from aol.core.state import SubAgentBrief
from aol.harness.budget import Budget
from aol.harness.models import ModelUnavailable
from aol.mcp_server.contracts import STOPS_JOB, ToolResult, ToolStatus
from tests.fake_model import FakeModels
from tests.test_graph import CONFIG, graph_with, run, start
from tests.test_planner import plan_answer

ANGLE = {
    "id": "pricing",
    "title": "Pricing",
    "objective": "Find the API prices of Claude Opus 5.1",
    "serves": ["Pricing of each tool"],
    "key_questions": ["What does Opus 5.1 cost per million tokens?"],
    "done_when": "the official price is found, or confirmed not public",
    "search_hints": {"queries": ["Claude Opus 5.1 pricing", "Opus 5.1 API price", "third query"]},
    "freshness_days": 30,
    "budget_share": 1.0,
}


class ScriptedTools:
    """search: two hits per query (one with the provider's saved text); fetch: ok unless the URL has
    'blocked'; extract_facts: one fact per snapshot."""

    def __init__(self, memory: list[dict[str, Any]] | None = None, searches_left: int | None = None) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.memory = memory or []  # what memory_lookup finds
        self.searches_left = searches_left  # None: no daily limit; else searches before it refuses

    async def call(self, name: str, args: dict[str, Any]) -> ToolResult:
        self.calls.append((name, args))
        if name == "search" and self.searches_left is not None:
            if self.searches_left <= 0:
                return ToolResult(status=ToolStatus.REFUSED, error="daily search limit reached",
                                  data={STOPS_JOB: True})  # fmt: skip
            self.searches_left -= 1
        if name == "search":
            slug = args["query"].replace(" ", "-").lower()
            hits = [
                {"title": f"Page about {args['query']}", "url": f"https://site.com/{slug}", "snippet": "a"},
                {"title": "Provider text", "url": f"https://prov.com/{slug}", "snippet": "s",
                 "snapshot_id": f"prov-{slug}"},
            ]  # fmt: skip
            return ToolResult(status=ToolStatus.OK, data={"hits": hits})
        if name == "fetch":
            pages = [
                {"url": u, "status": "blocked", "detail": "robots"}
                if "blocked" in u
                else {"url": u, "status": "ok", "snapshot_id": f"snap-{u.rsplit('/', 1)[-1]}"}
                for u in args["urls"]
            ]
            return ToolResult(status=ToolStatus.OK, data={"pages": pages})
        if name == "extract_facts":
            sid = args["snapshot_id"]
            return ToolResult(
                status=ToolStatus.OK, data={"facts": [{"id": f"f-{sid}", "fact": f"fact from {sid}"}]}
            )
        if name == "memory_lookup":
            return ToolResult(status=ToolStatus.OK, data={"facts": self.memory, "below_cutoff": 0})
        return ToolResult(status=ToolStatus.INVALID_INPUT, error="unknown tool")

    def names(self) -> list[str]:
        return [name for name, _ in self.calls]


def task(round_: int = 1, **extra: Any) -> ResearchTask:
    fields: dict[str, Any] = {"job_id": "job-1", "angle": ANGLE, "round": round_, "gap": "", "depth": "quick",
                              "goal": "Pick a model", **extra}  # fmt: skip
    return ResearchTask(**fields)  # type: ignore[typeddict-item]


def step(**fields: Any) -> dict[str, Any]:
    return {"gap": "price", "read": [], "searches": [], "done": False, "why_done": "", **fields}


async def test_seed_searches_then_read_by_number_then_done() -> None:
    tools = ScriptedTools()
    models = FakeModels({"subagent": [step(read=[1, 2]), step(done=True, why_done="price found")]})
    result, flags = await Researcher(models, tools).run(task())
    searches = [a["query"] for n, a in tools.calls if n == "search"]
    assert searches == ["Claude Opus 5.1 pricing", "Opus 5.1 API price"]  # 2 seeds, no model call
    fetched = [a["urls"] for n, a in tools.calls if n == "fetch"]
    assert fetched == [["https://site.com/claude-opus-5.1-pricing"]]  # result 2 had provider text: no fetch
    extracted = sorted(a["snapshot_id"] for n, a in tools.calls if n == "extract_facts")
    assert extracted == ["prov-claude-opus-5.1-pricing", "snap-claude-opus-5.1-pricing"]
    assert sorted(result["fact_ids"]) == ["f-prov-claude-opus-5.1-pricing", "f-snap-claude-opus-5.1-pricing"]
    assert "done: price found" in result["summary"]
    assert flags == []


async def test_the_model_sees_numbers_titles_and_facts_never_urls_to_type() -> None:
    tools = ScriptedTools()
    models = FakeModels({"subagent": [step(read=[1]), step(done=True)]})
    await Researcher(models, tools).run(task())
    first, second = models.prompts[0][2]["state"], models.prompts[1][2]["state"]
    assert "[1] Page about Claude Opus 5.1 pricing (site.com)" in first
    assert "Unread search results" in first
    assert "fact from snap-claude-opus-5.1-pricing" in second
    assert "1 new fact(s)" in second  # the page read, and what it gave
    assert '"objective"' in models.prompts[0][1]["brief"]


async def test_unknown_numbers_and_repeated_queries_are_ignored() -> None:
    tools = ScriptedTools()
    models = FakeModels({"subagent": [step(read=[99], searches=["Claude Opus 5.1 pricing", "new query"]),
                                      step(done=True)]})  # fmt: skip
    await Researcher(models, tools).run(task())
    searches = [a["query"] for n, a in tools.calls if n == "search"]
    assert searches == ["Claude Opus 5.1 pricing", "Opus 5.1 API price", "new query"]
    # round 1 read nothing (99 is unknown); the reads after it are the no-facts policy refusing "done"
    assert tools.names()[:4] == ["memory_lookup", "search", "search", "search"]


async def test_done_with_no_facts_is_refused_while_results_are_left() -> None:
    tools = ScriptedTools()
    off = [{"n": 1, "kind": "off_topic"}]
    models = FakeModels({"subagent": [step(done=True, why_done="seems clear", sources=off), step(done=True)]})
    lines: list[str] = []
    result, _ = await Researcher(models, tools, lines.append).run(task())
    fetched = [a for n, a in tools.calls if n == "fetch"]
    extracted = [a["snapshot_id"] for n, a in tools.calls if n == "extract_facts"]
    # results 2 and 3 are read (1 was marked off topic): 2 has the provider's text, 3 is fetched
    assert extracted[0] == "prov-claude-opus-5.1-pricing"
    assert fetched == [{"urls": ["https://site.com/opus-5.1-api-price"]}]
    assert any("stop refused (no facts yet: seems clear)" in line for line in lines)
    assert result["fact_ids"]  # the second "done" is accepted: the angle now has facts
    assert "stopped: done" in result["summary"]


async def test_done_with_no_facts_stands_when_nothing_is_left_to_read() -> None:
    tools = ScriptedTools()
    models = FakeModels({"subagent": [step(done=True)]})
    gap = task(2, previous_summary="nothing yet")  # round 2: no seed searches, so no results to read
    result, _ = await Researcher(models, tools).run(gap)
    assert tools.calls == []
    assert "nothing found to read (done" in result["summary"]


async def test_a_page_that_cannot_be_read_is_noted() -> None:
    tools = ScriptedTools()
    blocked = {**ANGLE, "search_hints": {"queries": ["blocked site"]}}
    models = FakeModels({"subagent": [step(read=[1]), step(done=True)]})
    await Researcher(models, tools).run(task(angle=blocked))
    assert "not read (blocked: robots)" in models.prompts[1][2]["state"]


async def test_loop_guard_stops_after_two_rounds_with_nothing_new() -> None:
    tools = ScriptedTools()
    models = FakeModels({"subagent": [step(searches=["Opus 5.1 API price"])] * 5})  # always a repeat
    deep = {**ANGLE, "budget_share": 1.0}
    result, _ = await Researcher(models, tools).run(task(angle=deep, depth="deep"))
    assert "nothing new in 2 rounds" in result["summary"]
    assert len(models.prompts) == 2


async def test_round_budget_ends_the_angle() -> None:
    tools = ScriptedTools()
    small = {**ANGLE, "budget_share": 0.25}  # standard: 8 rounds x 0.25 = 2, raised to the minimum of 3
    models = FakeModels({"subagent": [step(read=[n]) for n in range(1, 6)]})  # new facts every round
    result, _ = await Researcher(models, tools).run(task(angle=small, depth="standard"))
    assert len(models.prompts) == 3
    assert "round budget used" in result["summary"]


async def test_page_budget_caps_reads() -> None:
    tools = ScriptedTools()
    tiny = {**ANGLE, "budget_share": 0.1}  # quick: 12 pages x 0.1 = 1 page
    models = FakeModels({"subagent": [step(read=[1, 3]), step(done=True)]})
    await Researcher(models, tools).run(task(angle=tiny))
    assert len([n for n in tools.names() if n == "extract_facts"]) == 1


async def test_model_down_stops_the_angle_with_a_flag() -> None:
    models = FakeModels({"subagent": [ModelUnavailable("Ollama is not running")]})
    result, flags = await Researcher(models, ScriptedTools()).run(task())
    assert "model error" in result["summary"]
    assert "Ollama is not running" in flags[0]


async def test_gap_round_keeps_round_one_facts_and_skips_seeds() -> None:
    tools = ScriptedTools()
    models = FakeModels(
        {"subagent": [step(searches=["Opus 5.1 price per token"]), step(read=[1]), step(done=True)]}
    )
    gap = task(
        2,
        previous_fact_ids=["old-fact"],
        previous_summary="1 fact, no official price",
        open_questions=["What is the official price?"],
    )
    gap["gap"] = "thin"
    result, _ = await Researcher(models, tools).run(gap)
    assert tools.calls[0] == ("search", {"query": "Opus 5.1 price per token", "max_results": 6})
    assert result["fact_ids"][0] == "old-fact"
    assert len(result["fact_ids"]) == 2
    assert "rated 'thin'" in models.prompts[0][1]["gap"]
    assert "still unanswered: What is the official price?" in models.prompts[0][1]["gap"]


def test_view_with_nothing_yet() -> None:
    run = AngleRun(angle=SubAgentBrief.model_validate(ANGLE), budget=Budget(rounds=1, pages=1))
    view = angle_view(run)
    assert view.count("(none)") == 4


async def test_research_runs_for_real_in_the_graph() -> None:
    class ReadOnceThenDone(FakeModels):
        """Angles run in parallel, so answers depend on what the angle has, not on call order."""

        async def complete_json(self, prompt: Any, schema: Any, values: Any = None, untrusted: Any = None,
                                max_output_tokens: int | None = None) -> Any:  # fmt: skip
            if prompt.name == "subagent":
                fresh = "Facts found so far (0)" in (untrusted or {}).get("state", "")
                return schema.model_validate(step(read=[1]) if fresh else step(done=True))
            return await super().complete_json(prompt, schema, values, untrusted, max_output_tokens)

    models = ReadOnceThenDone({"planner": [plan_answer()]})
    progress: list[str] = []
    graph = graph_with(Stages(models=models, tools=ScriptedTools(), progress=progress.append))
    await run(graph, start())
    angles = (await graph.aget_state(CONFIG)).values["angles"]
    assert all(len(a["fact_ids"]) == 1 for a in angles.values())
    assert any(line.startswith("pricing: round 1") for line in progress)


def test_no_means_nothing_else_to_change(monkeypatch: pytest.MonkeyPatch) -> None:
    from aol.core.state import Plan

    plan = Plan.model_validate(
        plan_answer(
            questions_for_user=[{"question": "Q?", "why": "w", "options": ["A", "B"], "default": "A"}]
        )
    )
    replies = iter(["2", "no"])
    monkeypatch.setattr(cli_jobs.typer, "prompt", lambda *a, **k: next(replies))
    monkeypatch.setattr(cli_jobs.sys.stdin, "isatty", lambda: True)

    pause = Interrupt(value={"plan": plan.model_dump(mode="json"), "plan_version": 1})
    answer = cli_jobs.ask_review(pause)
    assert answer == {"action": "edit", "edits": 'Answer to "Q?": B'}


# ---- sources, last round, repeats ----


async def test_a_primary_source_is_read_even_if_the_model_skips_it() -> None:
    tools = ScriptedTools()
    labels = [{"n": 1, "kind": "secondary"}, {"n": 2, "kind": "primary"}, {"n": 3, "kind": "off_topic"}]
    models = FakeModels({"subagent": [step(sources=labels, read=[1]), step(done=True)]})
    await Researcher(models, tools).run(task())
    extracted = [a["snapshot_id"] for n, a in tools.calls if n == "extract_facts"]
    assert extracted[0] == "prov-claude-opus-5.1-pricing"  # result 2, the primary one, read first
    second_view = models.prompts[1][2]["state"]
    assert "[3]" not in second_view.split("Pages already read:")[0]  # off-topic result left the list


async def test_last_round_is_marked_and_its_searches_are_dropped() -> None:
    tools = ScriptedTools()
    small = {**ANGLE, "budget_share": 0.25}  # standard: 3 rounds, 5 searches, 8 pages
    rounds = [step(read=[1], searches=["a"]), step(read=[2], searches=["b"]), step(read=[3], searches=["c"])]
    models = FakeModels({"subagent": rounds})
    await Researcher(models, tools).run(task(angle=small, depth="standard"))
    queries = [a["query"] for n, a in tools.calls if n == "search"]
    assert "b" in queries
    assert "c" not in queries  # its results could never be read
    assert "LAST round" in models.prompts[2][1]["budget"]
    assert "LAST round" not in models.prompts[1][1]["budget"]


async def test_each_extraction_knows_the_facts_found_before_it() -> None:
    tools = ScriptedTools()
    models = FakeModels({"subagent": [step(read=[1, 2]), step(done=True)]})
    await Researcher(models, tools).run(task())
    known = [a["known"] for n, a in tools.calls if n == "extract_facts"]
    assert known[0] == []
    assert known[1] == ["fact from prov-claude-opus-5.1-pricing"] or known[1] == [
        "fact from snap-claude-opus-5.1-pricing"
    ]


class ReserveTools(ScriptedTools):
    def __init__(self) -> None:
        super().__init__()
        self.released = 0

    def release_reserve(self) -> None:
        self.released += 1


async def test_gap_round_releases_the_reserve_and_round_one_does_not() -> None:
    tools = ReserveTools()
    models = FakeModels({"subagent": [step(done=True), step(done=True)]})
    await Stages(models=models, tools=tools).research(task(1))
    assert tools.released == 0
    await Stages(models=models, tools=tools).research(task(2, previous_fact_ids=["f"]))
    assert tools.released == 1


async def test_round_one_plans_with_the_share_left_after_the_reserve() -> None:
    models = FakeModels({"subagent": [step(done=True)] * 3})
    await Researcher(models, ScriptedTools()).run(task(1))  # quick: 12 pages; 20% kept for the gap round
    assert "10 pages" in models.prompts[0][1]["budget"]


async def test_daily_limit_stops_the_angle_and_says_so() -> None:
    tools = ScriptedTools(searches_left=0)
    models = FakeModels({"subagent": [step(searches=["more"])] * 5})
    result, _ = await Researcher(models, tools).run(task())
    assert result["searches_stopped"] == "daily search limit reached"
    assert result["summary"].endswith("stopped: searches stopped: daily search limit reached")
    assert models.prompts == []  # nothing to read and nothing to search: no model call


async def test_results_found_before_the_daily_limit_are_still_read() -> None:
    tools = ScriptedTools(searches_left=1)  # the first seed query works, the second is refused
    models = FakeModels({"subagent": [step(read=[1, 2], searches=["more"]), step(done=True, why_done="ok")]})
    result, _ = await Researcher(models, tools).run(task())
    assert tools.names().count("extract_facts") == 2
    assert len(result["fact_ids"]) == 2
    assert result["searches_stopped"] == "daily search limit reached"


async def test_seed_searches_stay_within_the_angle_allowance() -> None:
    tools = ScriptedTools()
    models = FakeModels({"subagent": [step(done=True, why_done="ok")]})
    await Researcher(models, tools).run(task(allowance={"searches": 1, "pages": 2}))
    assert tools.names().count("search") == 1
