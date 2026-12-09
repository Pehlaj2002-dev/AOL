"""The research graph's flow and limits, with placeholder stages and an in-memory checkpointer."""

import contextlib
from collections.abc import AsyncIterator
from typing import Any

import pytest
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command
from typer.testing import CliRunner

from aol.cli import jobs as cli_jobs
from aol.cli.main import app
from aol.core.graph import Graph, build_graph
from aol.core.job import CoverageRating, JobState, JobStatus, ResearchTask, VerifyResult
from aol.core.jobs import JobRow
from aol.core.nodes import Stages
from aol.core.state import JobRequest

CONFIG: RunnableConfig = {"configurable": {"thread_id": "job-1"}}


class FakeJobs:
    def __init__(self) -> None:
        self.statuses: list[str] = []
        self.error: str | None = None

    async def create(self, request: JobRequest) -> str:
        return "job-1"

    async def set_status(self, job_id: str, status: JobStatus, error: str | None = None) -> None:
        if not self.statuses or self.statuses[-1] != status:
            self.statuses.append(status)
        self.error = error

    async def get(self, job_id: str) -> JobRow | None:
        return None


def start(depth: str = "quick", hitl: bool = False) -> dict[str, Any]:
    request = JobRequest(question="Compare Claude and GPT for coding agents", depth=depth, human_in_loop=hitl)  # type: ignore[arg-type]
    return {"job_id": "job-1", "request": request.model_dump(mode="json")}


async def run(graph: Graph, first: Any) -> list[str]:
    """Run until the graph stops; return the stages that ran, in order."""
    ran: list[str] = []
    async for update in graph.astream(first, CONFIG, stream_mode="updates"):
        ran.extend(node for node in update if node != "__interrupt__")
    return ran


def graph_with(stages: Stages | None = None, jobs: FakeJobs | None = None) -> Graph:
    return build_graph(stages, jobs, InMemorySaver())


async def test_without_hitl_runs_every_stage_with_parallel_research() -> None:
    jobs = FakeJobs()
    graph = graph_with(jobs=jobs)
    ran = await run(graph, start())
    assert ran == [
        "fill_slots", "plan", "plan_check", "research", "research", "research",
        "coverage", "angle_notes", "write", "verify", "brief_check", "save",
    ]  # fmt: skip
    state = (await graph.aget_state(CONFIG)).values
    assert state["status"] == "done"
    assert set(state["angles"]) == {"angle_1", "angle_2", "angle_3"}
    assert jobs.statuses == ["planning", "researching", "writing", "verifying", "done"]


async def test_hitl_pauses_after_the_checked_plan_and_edit_goes_back_to_plan() -> None:
    jobs = FakeJobs()
    graph = graph_with(jobs=jobs)
    assert await run(graph, start(hitl=True)) == ["fill_slots", "plan", "plan_check"]
    paused = await graph.aget_state(CONFIG)
    assert paused.next == ("hitl_confirm",)
    assert jobs.statuses[-1] == "awaiting_confirmation"

    ran = await run(graph, Command(resume={"action": "edit", "edits": "focus on pricing"}))
    assert ran == ["hitl_confirm", "plan", "plan_check"]  # revised plan, checked, shown again
    revised = (await graph.aget_state(CONFIG)).values
    assert revised["plan_version"] == 2
    assert "focus on pricing" in revised["plan"]["planning_notes"]

    ran = await run(graph, Command(resume={"action": "confirm"}))
    assert ran[:2] == ["hitl_confirm", "research"]
    assert (await graph.aget_state(CONFIG)).values["status"] == "done"


class BadPlanStages(Stages):
    """The planner returns an invalid plan for its first `bad` tries."""

    def __init__(self, bad: int) -> None:
        self.bad = bad
        self.seen_errors: list[list[str]] = []

    async def plan(self, state: JobState) -> dict[str, Any]:
        self.seen_errors.append(state.get("plan_errors", []))
        update = await super().plan(state)
        if self.bad > 0:
            self.bad -= 1
            update["plan"]["subagents"] = []
        return update


async def test_invalid_plan_is_retried_once_with_its_errors() -> None:
    stages = BadPlanStages(bad=1)
    graph = graph_with(stages)
    ran = await run(graph, start())
    assert ran[:4] == ["fill_slots", "plan", "plan_check", "plan"]
    assert stages.seen_errors[0] == []
    assert any("subagents" in e for e in stages.seen_errors[1])
    assert (await graph.aget_state(CONFIG)).values["status"] == "done"


async def test_plan_failing_twice_fails_the_job() -> None:
    jobs = FakeJobs()
    graph = graph_with(BadPlanStages(bad=2), jobs)
    ran = await run(graph, start())
    assert ran == ["fill_slots", "plan", "plan_check", "plan", "plan_check", "fail"]
    assert jobs.statuses[-1] == "failed"
    assert jobs.error is not None
    assert "failed its check 2 times" in jobs.error


class ThinStages(Stages):
    """Every angle stays thin, however often it is researched."""

    def __init__(self) -> None:
        self.rounds: list[int] = []

    async def research(self, task: ResearchTask) -> dict[str, Any]:
        self.rounds.append(task["round"])
        return await super().research(task)

    async def rate_coverage(self, state: JobState) -> tuple[dict[str, CoverageRating], list[str]]:
        thin = CoverageRating(coverage="thin", open_questions=["what is still missing?"])
        return dict.fromkeys(state.get("angles", {}), thin), []


class LimitStages(ThinStages):
    """Every search is refused by the daily limit; `facts` says whether angles found any before that."""

    def __init__(self, facts: bool) -> None:
        super().__init__()
        self.facts = facts

    async def research(self, task: ResearchTask) -> dict[str, Any]:
        update = await super().research(task)
        for result in update["angles"].values():
            result["searches_stopped"] = "daily search limit reached"
            result["fact_ids"] = ["f1"] if self.facts else []
        return update


async def test_daily_limit_with_no_facts_fails_the_job_without_a_gap_round() -> None:
    jobs = FakeJobs()
    stages = LimitStages(facts=False)
    graph = graph_with(stages, jobs)
    ran = await run(graph, start())
    assert ran[-2:] == ["coverage", "fail"]
    assert stages.rounds == [1, 1, 1]
    assert jobs.statuses[-1] == "failed"
    assert jobs.error == "no searches left: daily search limit reached"


async def test_daily_limit_after_some_facts_writes_with_a_flag_and_no_gap_round() -> None:
    stages = LimitStages(facts=True)
    graph = graph_with(stages)
    await run(graph, start())
    assert stages.rounds == [1, 1, 1]
    state = (await graph.aget_state(CONFIG)).values
    assert state["status"] == "done"
    assert "searches stopped before research finished: daily search limit reached" in state["flags"]


class StoppedSearchStages(Stages):
    async def fill_slots(self, state: JobState) -> dict[str, Any]:
        return {"error": "no searches left: daily search limit reached"}


async def test_no_searches_at_the_start_fails_before_planning() -> None:
    jobs = FakeJobs()
    ran = await run(graph_with(StoppedSearchStages(), jobs), start())
    assert ran == ["fill_slots", "fail"]
    assert jobs.error == "no searches left: daily search limit reached"


async def test_gap_round_runs_once_never_twice() -> None:
    stages = ThinStages()
    graph = graph_with(stages)
    await run(graph, start())
    assert sorted(stages.rounds) == [1, 1, 1, 2, 2, 2]
    state = (await graph.aget_state(CONFIG)).values
    assert state["angles"]["angle_1"]["open_questions"] == ["what is still missing?"]
    assert state["open_gaps"] == ["angle_1", "angle_2", "angle_3"]
    assert state["status"] == "done"


class StrictVerify(Stages):
    def __init__(self, removed: float = 0.0, brief_ok: bool = True) -> None:
        self.writes = 0
        self.removed = removed
        self.brief_ok = brief_ok

    async def write(self, state: JobState) -> dict[str, Any]:
        self.writes += 1
        return await super().write(state)

    async def check_sentences(self, state: JobState) -> VerifyResult:
        return VerifyResult(needs_rewrite=True, removed_share=self.removed)

    async def brief_served(self, state: JobState) -> bool:
        return self.brief_ok


async def test_rewrite_happens_once_never_twice() -> None:
    stages = StrictVerify()
    graph = graph_with(stages)
    ran = await run(graph, start())
    assert stages.writes == 2
    assert ran[-6:] == ["write", "verify", "write", "verify", "brief_check", "save"]


async def test_too_many_removed_sentences_and_failed_brief_flag_the_report() -> None:
    graph = graph_with(StrictVerify(removed=0.3, brief_ok=False))
    await run(graph, start())
    flags = (await graph.aget_state(CONFIG)).values["flags"]
    assert flags == [
        "30% of sentences removed (more than 20%)",
        "brief check failed: the report may not serve the goal",
    ]


class CrashOnce(Stages):
    def __init__(self) -> None:
        self.crashed = False
        self.research_runs = 0

    async def research(self, task: ResearchTask) -> dict[str, Any]:
        self.research_runs += 1
        return await super().research(task)

    async def angle_notes(self, state: JobState) -> dict[str, Any]:
        if not self.crashed:
            self.crashed = True
            raise RuntimeError("model went away")
        return await super().angle_notes(state)


async def test_crashed_job_resumes_from_its_last_saved_stage() -> None:
    stages = CrashOnce()
    graph = graph_with(stages)
    with contextlib.suppress(RuntimeError):
        await run(graph, start())
    assert (await graph.aget_state(CONFIG)).next == ("angle_notes",)
    ran = await run(graph, None)  # resume: no new input
    assert ran == ["angle_notes", "write", "verify", "brief_check", "save"]
    assert stages.research_runs == 3  # research was not done again
    assert (await graph.aget_state(CONFIG)).values["status"] == "done"


def test_aol_run_streams_every_stage_without_a_database(monkeypatch: pytest.MonkeyPatch) -> None:
    @contextlib.asynccontextmanager
    async def no_tools(depth: str, tracer: object = None) -> AsyncIterator[None]:
        yield None

    monkeypatch.setattr(cli_jobs, "Stages", lambda **_: Stages())  # placeholder stages: no Ollama
    monkeypatch.setattr(cli_jobs, "open_tools", no_tools)  # no MCP server subprocess
    result = CliRunner().invoke(app, ["run", "What is Tavily's free plan?", "--depth", "quick"])
    assert result.exit_code == 0, result.output
    assert "job state kept in memory only" in result.output
    for stage in ("fill_slots", "plan", "research", "coverage", "write", "verify", "save"):
        assert f"▶ {stage}" in result.output
    assert "status: done" in result.output


def test_aol_run_exits_1_when_the_job_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    @contextlib.asynccontextmanager
    async def no_tools(depth: str, tracer: object = None) -> AsyncIterator[None]:
        yield None

    monkeypatch.setattr(
        cli_jobs, "Stages", lambda **_: BadPlanStages(bad=2)
    )  # the plan fails its check twice
    monkeypatch.setattr(cli_jobs, "open_tools", no_tools)
    result = CliRunner().invoke(app, ["run", "What is Tavily's free plan?", "--depth", "quick"])
    assert result.exit_code == 1, result.output
    assert "status: failed" in result.output
