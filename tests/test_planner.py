"""The planner stage: prompt inputs, repair, retries with plan_check's errors, HITL revise. Offline."""

import re
from datetime import date
from typing import Any

from langgraph.types import Command

from aol.core.nodes import Stages
from aol.core.planner import PlanDraft, make_plan, planner_values, repair
from aol.core.state import JobRequest, Plan
from aol.harness.models import ModelUnavailable
from aol.harness.prompts import load_prompt
from tests.fake_model import FakeModels
from tests.test_graph import CONFIG, FakeJobs, graph_with, run, start

TODAY = date(2026, 12, 9)
FINDINGS = ["Pricing of each tool", "Coding benchmark results"]


def angle(angle_id: str, serves: str, share: float, **extra: Any) -> dict[str, Any]:
    return {
        "id": angle_id,
        "title": angle_id.replace("_", " "),
        "objective": f"Research {angle_id}",
        "serves": [serves],
        "key_questions": [f"What is known about {angle_id}?"],
        "done_when": "two sources, or confirmed not public",
        "search_hints": {"queries": [angle_id]},
        "freshness_days": 30,
        "budget_share": share,
        **extra,
    }


def plan_answer(*angles: dict[str, Any], **extra: Any) -> dict[str, Any]:
    return {
        "brief": {"goal": "Pick a model", "subject": "Claude vs GPT", "required_findings": FINDINGS},
        "subagents": list(angles)
        or [angle("pricing", FINDINGS[0], 0.5), angle("benchmarks", FINDINGS[1], 0.5)],
        **extra,
    }


PLACEHOLDERS = r"\{(request|context|depth|max_subagents|today|time_range|region|errors|plan|edits)\}"
REQUEST = JobRequest(question="Compare Claude and GPT for coding agents", depth="quick", region="Pakistan")


# ---- repair ----


def test_good_plan_passes_unchanged() -> None:
    plan = repair(PlanDraft.model_validate(plan_answer()))
    Plan.model_validate(plan)
    assert [a["budget_share"] for a in plan["subagents"]] == [0.5, 0.5]


def test_budget_shares_are_rescaled_to_one() -> None:
    draft = PlanDraft.model_validate(
        plan_answer(
            angle("pricing", FINDINGS[0], 0.4),
            angle("benchmarks", FINDINGS[1], 0.4),
            angle("old_profile", FINDINGS[1], 0.3, reuse_memory=True),
        )
    )
    plan = repair(draft)
    Plan.model_validate(plan)
    assert [a["budget_share"] for a in plan["subagents"]] == [0.5, 0.5, 0.3]  # memory angles not counted


def test_serves_with_other_case_and_spacing_is_matched() -> None:
    draft = PlanDraft.model_validate(
        plan_answer(angle("pricing", "pricing of  each TOOL", 0.5), angle("benchmarks", FINDINGS[1], 0.5))
    )
    plan = repair(draft)
    assert plan["subagents"][0]["serves"] == [FINDINGS[0]]
    Plan.model_validate(plan)


def test_unknown_finding_is_left_for_plan_check() -> None:
    draft = PlanDraft.model_validate(
        plan_answer(angle("pricing", "Something else", 0.5), angle("benchmarks", FINDINGS[1], 0.5))
    )
    plan = repair(draft)
    assert plan["subagents"][0]["serves"] == ["Something else"]


# ---- prompt inputs ----


def test_every_placeholder_is_filled() -> None:
    values = planner_values(REQUEST, TODAY, ["subagents: too many"])
    for name in ("planner", "planner_revise"):
        text = load_prompt(name).render(**values, plan="{}", edits="drop pricing")
        assert not re.findall(
            r"\{(request|context|depth|max_subagents|today|time_range|region|errors|plan|edits)\}", text
        )
    assert values["max_subagents"] == "3"
    assert values["region"] == "Pakistan"
    assert values["time_range"] == "(not set)"
    assert "subagents: too many" in values["errors"]


def test_first_try_has_no_errors_block() -> None:
    assert planner_values(REQUEST, TODAY, [])["errors"] == ""


async def test_new_plan_uses_the_planner_prompt() -> None:
    models = FakeModels({"planner": [plan_answer()]})
    plan = await make_plan(models, REQUEST, today=TODAY)
    Plan.model_validate(plan)
    name, values, untrusted = models.prompts[0]
    assert name == "planner"
    assert values["request"] == REQUEST.question
    assert untrusted == {}


async def test_edit_uses_the_revise_prompt_with_the_last_plan() -> None:
    models = FakeModels({"planner_revise": [plan_answer()]})
    previous = plan_answer()
    await make_plan(models, REQUEST, today=TODAY, previous=previous, edits="drop pricing")
    name, values, _ = models.prompts[0]
    assert name == "planner_revise"
    assert values["edits"] == "drop pricing"
    assert '"Pick a model"' in values["plan"]


# ---- in the graph ----


async def test_real_planner_runs_in_the_graph() -> None:
    models = FakeModels({"planner": [plan_answer()]})
    graph = graph_with(Stages(models=models))
    ran = await run(graph, start())
    assert ran[:5] == ["fill_slots", "plan", "plan_check", "research", "research"]
    state = (await graph.aget_state(CONFIG)).values
    assert state["status"] == "done"
    assert set(state["angles"]) == {"pricing", "benchmarks"}


async def test_plan_check_errors_reach_the_planner_on_its_retry() -> None:
    too_many = [angle(f"angle_{n}", FINDINGS[n % 2], 0.25) for n in range(4)]  # quick allows 3
    models = FakeModels({"planner": [plan_answer(*too_many)], "planner_revise": [plan_answer()]})
    graph = graph_with(Stages(models=models))
    ran = await run(graph, start())
    assert ran[:4] == ["fill_slots", "plan", "plan_check", "plan"]
    name, values, _ = [p for p in models.prompts if p[0].startswith("planner")][1]
    assert name == "planner_revise"  # the retry fixes the last plan rather than starting again
    assert "exceed the quick limit of 3" in values["errors"]
    assert '"angle_3"' in values["plan"]
    assert (await graph.aget_state(CONFIG)).values["status"] == "done"


async def test_model_down_twice_fails_the_job_with_a_flag() -> None:
    down = ModelUnavailable("Ollama is not running")
    jobs = FakeJobs()
    graph = graph_with(Stages(models=FakeModels({"planner": [down, down]})), jobs)
    ran = await run(graph, start())
    assert ran == ["fill_slots", "plan", "plan_check", "plan", "plan_check", "fail"]
    state = (await graph.aget_state(CONFIG)).values
    assert any("Ollama is not running" in f for f in state["flags"])
    assert jobs.error is not None
    assert "planner call failed" in jobs.error


async def test_hitl_edit_revises_the_plan() -> None:
    revised = plan_answer(angle("benchmarks", FINDINGS[1], 1.0))
    revised["brief"]["required_findings"] = [FINDINGS[1]]
    models = FakeModels({"planner": [plan_answer()], "planner_revise": [revised]})
    graph = graph_with(Stages(models=models))
    assert await run(graph, start(hitl=True)) == ["fill_slots", "plan", "plan_check"]
    await run(graph, Command(resume={"action": "edit", "edits": "drop pricing"}))
    paused = (await graph.aget_state(CONFIG)).values
    assert [a["id"] for a in paused["plan"]["subagents"]] == ["benchmarks"]
    assert paused["plan_version"] == 2
