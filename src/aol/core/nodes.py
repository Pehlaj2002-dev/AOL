"""The research stages (docs/PRD.md §3), one method each.

Every method gets the job state and returns only what it changes. Real stages so far: `plan` (when a model
client is given). The rest are PLACEHOLDERS: small, valid output so the whole graph runs end to end; the real
stage replaces the method body on its day (docs/implementation-plan.md). Tests subclass `Stages` to drive
the routing.
"""

import asyncio
from datetime import date
from typing import Any

from aol.config import get_settings
from aol.core.job import AngleResult, JobState, ResearchTask, VerifyResult
from aol.core.planner import make_plan
from aol.core.research import Progress, Researcher
from aol.core.slots import Tools, check_subject, merge_questions, planner_context, read_slots, search_matches
from aol.core.state import MAX_SUBAGENTS, JobRequest, Plan
from aol.harness.models import ModelError, Models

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
    """The research stages. Without `models` (tests, no Ollama), fill_slots and the planner are placeholders
    too; without `tools`, fill_slots skips its search."""

    models: Models | None = None
    tools: Tools | None = None
    progress: Progress | None = None
    _angle_slots: asyncio.Semaphore | None = None

    def __init__(
        self, models: Models | None = None, tools: Tools | None = None, progress: Progress | None = None
    ) -> None:
        self.models = models
        self.tools = tools
        self.progress = progress
        self._angle_slots = asyncio.Semaphore(get_settings().aol_parallel_angles)

    async def fill_slots(self, state: JobState) -> dict[str, Any]:
        """core/slots.py: one quick search for entity matches, then Qwen fills subject, goal and scope.
        Never fails the job: what goes wrong becomes a flag and the planner gets less context."""
        if self.models is None:
            return {}
        request = JobRequest.model_validate(state["request"])
        flags: list[str] = []
        matches: list[dict[str, str]] = []
        if self.tools is not None:
            matches, flag = await search_matches(self.tools, request.question)
            flags += [flag] if flag else []
        try:
            slots = await read_slots(self.models, request, matches, date.today())
        except ModelError as exc:
            return {"slots": None, "entity_matches": matches, "flags": [*flags, f"fill_slots: {exc}"]}
        try:
            slots = await check_subject(self.models, request, slots, matches)
        except ModelError as exc:
            flags.append(f"fill_slots: subject check skipped: {exc}")
        return {"slots": slots.model_dump(mode="json"), "entity_matches": matches, "flags": flags}

    async def plan(self, state: JobState) -> dict[str, Any]:
        """The planner (core/planner.py). On a retry, `plan_errors` says what plan_check rejected;
        after a HITL edit, `review.edits` says what the user wants changed (planner_revise prompt)."""
        request = JobRequest.model_validate(state["request"])
        version = state.get("plan_version", 0) + 1
        review = state.get("review")
        edits = review.get("edits", "") if review and review["action"] == "edit" else ""
        if self.models is None:
            plan = placeholder_plan(request, version, edits).model_dump(mode="json")
            return {"plan": plan, "plan_version": version, "review": None}
        try:
            made = await make_plan(
                self.models,
                request,
                today=date.today(),
                errors=state.get("plan_errors", []),
                previous=state.get("plan"),
                edits=edits,
                context=planner_context(request, state.get("slots"), state.get("entity_matches", [])),
            )
        except ModelError as exc:
            # No plan: plan_check rejects the attempt, so the planner gets one more try, then the job fails.
            return {"plan": None, "plan_version": version, "review": None, "flags": [f"planner: {exc}"]}
        if edits:
            made["questions_for_user"] = []  # the user has answered and edited: do not ask again
        elif state.get("plan") is None:
            made = merge_questions(made, state.get("slots"))  # a first plan carries fill_slots' questions
        return {"plan": made, "plan_version": version, "review": None}

    async def research(self, task: ResearchTask) -> dict[str, Any]:
        """One sub-agent works its angle (core/research.py). Placeholder without models and tools."""
        if self.models is not None and self.tools is not None and self._angle_slots is not None:
            async with self._angle_slots:  # a few angles at a time: the local model answers one call at once
                result, flags = await Researcher(self.models, self.tools, self.progress).run(task)
            return {"angles": {result["angle_id"]: result}, "flags": flags}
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
