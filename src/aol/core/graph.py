"""The research graph (LangGraph). Stages follow docs/PRD.md §3:

    fill_slots → plan → plan_check (a failed check goes back to plan once)
    → [hitl_confirm if human_in_loop: the user only ever sees a plan that passed; "edit" goes back to plan]
    → research x N in parallel (one per angle) → coverage (+ one gap round, never two)
    → angle_notes → write → verify (+ one rewrite, never two) → brief_check → save

The stage bodies live in nodes.py (`Stages`). The rules that must hold whatever a stage does live here:
the planner gets one retry (FR3), HITL pauses with no timeout (FR4), at most one gap round (FR8), at most
one rewrite (FR10), > 20% removed or a failed brief check flags the report (FR11). Each stage also sets the
job's status (FR2). With a checkpointer, state is saved after every stage, so a crashed job resumes (FR13).
"""

from datetime import UTC, datetime
from typing import Any

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Send, interrupt
from pydantic import ValidationError

from aol.core.job import (
    MAX_PLAN_ATTEMPTS,
    MAX_REMOVED_SHARE,
    NEEDS_GAP_ROUND,
    AngleResult,
    JobState,
    JobStatus,
    ResearchTask,
    Review,
)
from aol.core.jobs import JobStore
from aol.core.nodes import Stages
from aol.core.state import JobRequest, Plan
from aol.harness.budget import round_allowances

NODES = (
    "fill_slots",
    "plan",
    "hitl_confirm",
    "plan_check",
    "research",
    "coverage",
    "angle_notes",
    "write",
    "verify",
    "brief_check",
    "save",
    "fail",
)

Graph = CompiledStateGraph[JobState, None, JobState, JobState]


def check_plan(state: JobState) -> list[str]:
    """Plan check (PRD §3 step 4): the plan validates and fits the depth. Returns the problems."""
    request = JobRequest.model_validate(state["request"])
    if state.get("plan") is None:
        return ["no plan: the planner call failed (see flags)"]
    try:
        Plan.model_validate(state.get("plan")).check_depth(request.depth)
    except ValidationError as exc:
        return [f"{'.'.join(str(p) for p in e['loc']) or 'plan'}: {e['msg']}" for e in exc.errors()]
    except ValueError as exc:
        return [str(exc)]
    return []


def needs_review(state: JobState) -> bool:
    """HITL is on and the user has not confirmed this plan yet (plan resets `review` on every new plan)."""
    review = state.get("review")
    confirmed = review is not None and review["action"] == "confirm"
    return bool(state["request"].get("human_in_loop")) and not confirmed


def research_tasks(state: JobState, angle_ids: list[str] | None, round_: int) -> list[Send]:
    """One `Send` per angle: LangGraph runs these research copies in parallel."""
    plan = Plan.model_validate(state.get("plan"))
    done = state.get("angles", {})
    sent = [a for a in plan.subagents if (angle_ids is None or a.id in angle_ids) and not a.reuse_memory]
    depth = str(state["request"].get("depth", "standard"))
    allowances = round_allowances(depth, {a.id: a.budget_share for a in sent}, round_)  # type: ignore[arg-type]
    return [
        Send(
            "research",
            ResearchTask(
                job_id=state["job_id"],
                angle=angle.model_dump(mode="json"),
                round=round_,
                gap=done[angle.id]["coverage"] if round_ > 1 and angle.id in done else "",
                depth=str(state["request"].get("depth", "standard")),
                goal=plan.brief.goal,
                previous_fact_ids=list(done[angle.id]["fact_ids"]) if round_ > 1 and angle.id in done else [],
                previous_summary=done[angle.id]["summary"] if round_ > 1 and angle.id in done else "",
                open_questions=list(done[angle.id].get("open_questions", []))
                if round_ > 1 and angle.id in done
                else [],
                started_at=state.get("started_at", ""),
                allowance=allowances.get(angle.id, {"searches": 0, "pages": 0}),
            ),
        )
        for angle in plan.subagents
        if angle_ids is None or angle.id in angle_ids
    ]


def build_graph(
    stages: Stages | None = None,
    jobs: JobStore | None = None,
    checkpointer: BaseCheckpointSaver[Any] | None = None,
) -> Graph:
    """The compiled graph. `stages`: placeholders unless given; `jobs`: where statuses go (None: nowhere)."""
    s = stages or Stages()

    async def mark(state: JobState, status: JobStatus, error: str | None = None) -> None:
        if jobs is not None:
            await jobs.set_status(state["job_id"], status, error)

    # ---- stages ----

    async def fill_slots(state: JobState) -> dict[str, Any]:
        await mark(state, "planning")
        started = state.get("started_at") or datetime.now(UTC).isoformat()
        return {**await s.fill_slots(state), "status": "planning", "started_at": started}

    async def plan(state: JobState) -> dict[str, Any]:
        await mark(state, "planning")
        return {**await s.plan(state), "status": "planning"}

    async def hitl_confirm(state: JobState) -> dict[str, Any]:
        await mark(state, "awaiting_confirmation")
        # Pauses the job here until `Command(resume=...)`. No timeout: it waits as long as it takes (FR4).
        answer = interrupt({"plan": state.get("plan"), "plan_version": state.get("plan_version", 1)})
        if answer.get("action") == "edit":
            return {"review": Review(action="edit", edits=str(answer.get("edits", ""))), "status": "planning"}
        await mark(state, "researching")
        return {"review": Review(action="confirm"), "status": "researching"}

    async def plan_check(state: JobState) -> dict[str, Any]:
        problems = check_plan(state)
        if not problems:
            status: JobStatus = "awaiting_confirmation" if needs_review(state) else "researching"
            await mark(state, status)
            return {"plan_errors": [], "plan_attempts": 0, "status": status}
        failures = state.get("plan_attempts", 0) + 1
        update: dict[str, Any] = {"plan_errors": problems, "plan_attempts": failures}
        if failures >= MAX_PLAN_ATTEMPTS:
            update["error"] = f"the plan failed its check {failures} times: " + "; ".join(problems)
        return update

    async def research(task: ResearchTask) -> dict[str, Any]:
        return await s.research(task)

    async def coverage(state: JobState) -> dict[str, Any]:
        ratings, flags = await s.rate_coverage(state)
        angles = state.get("angles", {})
        rated = {i: AngleResult(**{**angles[i], **r}) for i, r in ratings.items() if i in angles}
        gaps = [i for i, r in ratings.items() if r["coverage"] in NEEDS_GAP_ROUND]
        stopped = next((a["searches_stopped"] for a in angles.values() if a.get("searches_stopped")), None)
        if stopped:
            # No search works for the rest of the job: a gap round could only repeat the refusal.
            if not any(a["fact_ids"] for a in angles.values()):
                return {
                    "angles": rated,
                    "gap_round": [],
                    "flags": flags,
                    "error": f"no searches left: {stopped}",
                }
            flags = [*flags, f"searches stopped before research finished: {stopped}"]
            return {"angles": rated, "gap_round": [], "open_gaps": gaps, "flags": flags}
        if gaps and not state.get("gap_round_used", False):
            return {
                "angles": rated,
                "gap_round": gaps,
                "gap_round_used": True,
                "open_gaps": [],
                "flags": flags,
            }
        return {"angles": rated, "gap_round": [], "open_gaps": gaps, "flags": flags}

    async def angle_notes(state: JobState) -> dict[str, Any]:
        await mark(state, "writing")
        return {**await s.angle_notes(state), "status": "writing"}

    async def write(state: JobState) -> dict[str, Any]:
        await mark(state, "writing")
        return {**await s.write(state), "status": "writing"}

    async def verify(state: JobState) -> dict[str, Any]:
        await mark(state, "verifying")
        result = await s.check_sentences(state)
        used = state.get("rewrite_used", False)
        rewrite = result["needs_rewrite"] and not used
        flags = list(result.get("flags", []))
        share = result["removed_share"]
        if share > MAX_REMOVED_SHARE:
            flags.append(f"{share:.0%} of sentences removed (more than {MAX_REMOVED_SHARE:.0%})")
        update: dict[str, Any] = {}
        if "report" in result and "report_parts" in result:
            update = {"report": result["report"], "report_parts": result["report_parts"]}
        return {
            **update,
            "verify": {"needs_rewrite": result["needs_rewrite"], "removed_share": share},
            "rewrite": rewrite,
            "rewrite_used": used or rewrite,
            "flags": flags,
            "status": "verifying",
        }

    async def brief_check(state: JobState) -> dict[str, Any]:
        served = await s.brief_served(state)
        return {"flags": [] if served else ["brief check failed: the report may not serve the goal"]}

    async def save(state: JobState) -> dict[str, Any]:
        update = await s.save(state)
        await mark(state, "done")
        return {**update, "status": "done"}

    async def fail(state: JobState) -> dict[str, Any]:
        await mark(state, "failed", state.get("error"))
        return {"status": "failed"}

    # ---- routing ----

    def after_hitl(state: JobState) -> str | list[Send]:
        review = state.get("review")
        if review and review["action"] == "edit":
            return "plan"
        return research_tasks(state, None, round_=1)

    def after_plan_check(state: JobState) -> str | list[Send]:
        if state.get("error"):
            return "fail"
        if state.get("plan_errors"):
            return "plan"  # one retry, with the problems (FR3)
        if needs_review(state):
            return "hitl_confirm"
        return research_tasks(state, None, round_=1)

    def after_fill_slots(state: JobState) -> str:
        return "fail" if state.get("error") else "plan"

    def after_coverage(state: JobState) -> str | list[Send]:
        if state.get("error"):
            return "fail"
        gaps = state.get("gap_round", [])
        return research_tasks(state, gaps, round_=2) if gaps else "angle_notes"

    def after_verify(state: JobState) -> str:
        return "write" if state.get("rewrite") else "brief_check"

    graph = StateGraph(JobState)
    graph.add_node("fill_slots", fill_slots)
    graph.add_node("plan", plan)
    graph.add_node("hitl_confirm", hitl_confirm)
    graph.add_node("plan_check", plan_check)
    graph.add_node("research", research, input_schema=ResearchTask)  # type: ignore[arg-type]
    graph.add_node("coverage", coverage)
    graph.add_node("angle_notes", angle_notes)
    graph.add_node("write", write)
    graph.add_node("verify", verify)
    graph.add_node("brief_check", brief_check)
    graph.add_node("save", save)
    graph.add_node("fail", fail)

    graph.add_edge(START, "fill_slots")
    graph.add_conditional_edges("fill_slots", after_fill_slots, ["fail", "plan"])
    graph.add_edge("plan", "plan_check")
    graph.add_conditional_edges("hitl_confirm", after_hitl, ["plan", "research"])
    graph.add_conditional_edges("plan_check", after_plan_check, ["fail", "plan", "hitl_confirm", "research"])
    graph.add_edge("research", "coverage")
    graph.add_conditional_edges("coverage", after_coverage, ["fail", "research", "angle_notes"])
    graph.add_edge("angle_notes", "write")
    graph.add_edge("write", "verify")
    graph.add_conditional_edges("verify", after_verify, ["write", "brief_check"])
    graph.add_edge("brief_check", "save")
    graph.add_edge("save", END)
    graph.add_edge("fail", END)
    return graph.compile(checkpointer=checkpointer)
