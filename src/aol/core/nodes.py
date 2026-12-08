"""The research stages (docs/PRD.md §3), one method each.

Every method gets the job state and returns only what it changes. They are PLACEHOLDERS for now: no model,
no search. Each returns small, valid output so the whole graph runs end to end; the real stage replaces the
method body on its day (docs/implementation-plan.md). Tests subclass `Stages` to drive the routing.
"""

from typing import Any

from aol.core.job import AngleResult, JobState, ResearchTask, VerifyResult
from aol.core.state import MAX_SUBAGENTS, JobRequest, Plan

PLACEHOLDER = "(placeholder)"
PLACEHOLDER_ANGLES = 3  # never more than the depth allows


def placeholder_plan(request: JobRequest, version: int, edits: str = "") -> Plan:
    """A valid plan with a few generic angles, shaped like the planner's output."""
    count = min(PLACEHOLDER_ANGLES, MAX_SUBAGENTS[request.depth])
    finding = f"what is known about: {request.question}"
    angles = [
        {
            "id": f"angle_{n}",
            "title": f"Angle {n} {PLACEHOLDER}",
            "objective": f"Research part {n} of the question",
            "serves": [finding],
            "key_questions": [request.question],
            "done_when": "a placeholder answer exists",
            "search_hints": {"queries": [request.question]},
            "freshness_days": 30,
            "budget_share": round(1 / count, 3),
        }
        for n in range(1, count + 1)
    ]
    notes = f"placeholder plan v{version}" + (f"; user edits: {edits}" if edits else "")
    return Plan.model_validate(
        {
            "brief": {"goal": request.question, "subject": request.question, "required_findings": [finding]},
            "subagents": angles,
            "assumptions": [] if request.human_in_loop else ["ran on the planner's defaults (no HITL)"],
            "planning_notes": notes,
        }
    )


class Stages:
    """Placeholder stages. Override a method to plug in the real stage."""

    async def fill_slots(self, state: JobState) -> dict[str, Any]:
        """Day 3: Ollama (Qwen) pulls subject, goal, scope and output from the request."""
        return {}

    async def plan(self, state: JobState) -> dict[str, Any]:
        """Day 3: the planner prompt. On a retry, `plan_errors` says what plan_check rejected;
        after a HITL edit, `review.edits` says what the user wants changed (planner_revise prompt)."""
        request = JobRequest.model_validate(state["request"])
        version = state.get("plan_version", 0) + 1
        review = state.get("review")
        edits = review.get("edits", "") if review and review["action"] == "edit" else ""
        plan = placeholder_plan(request, version, edits)
        return {"plan": plan.model_dump(mode="json"), "plan_version": version, "review": None}

    async def research(self, task: ResearchTask) -> dict[str, Any]:
        """Day 5-6: one sub-agent works its angle (think -> up to 5 tool calls -> observe, per round)."""
        angle_id = task["angle"]["id"]
        result = AngleResult(
            angle_id=angle_id, round=task["round"], coverage="pending", fact_ids=[], summary=PLACEHOLDER
        )
        return {"angles": {angle_id: result}}

    async def rate_coverage(self, state: JobState) -> dict[str, str]:
        """Day 6: Jev (Choice) rates each angle against its done-when test. Returns angle id -> rating."""
        return dict.fromkeys(state.get("angles", {}), "answered")

    async def angle_notes(self, state: JobState) -> dict[str, Any]:
        """Day 6: per angle, takeaway, cited facts, inferences, gaps."""
        return {"notes": dict.fromkeys(state.get("angles", {}), PLACEHOLDER)}

    async def write(self, state: JobState) -> dict[str, Any]:
        """Day 7: the writer, from angle notes only."""
        angles = len(state.get("notes", {}))
        return {
            "report": f"Report {PLACEHOLDER}: {angles} angle(s) researched; real stages arrive Dec 10-17."
        }

    async def check_sentences(self, state: JobState) -> VerifyResult:
        """Day 7-8: citations and numbers/names in code, Jev judge for unclear sentences."""
        return VerifyResult(needs_rewrite=False, removed_share=0.0)

    async def brief_served(self, state: JobState) -> bool:
        """Day 8: Jev (Score) checks the report serves the goal."""
        return True

    async def save(self, state: JobState) -> dict[str, Any]:
        """Day 8: save report, sentences, citations and memory."""
        return {}
