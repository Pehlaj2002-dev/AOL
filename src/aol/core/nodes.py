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
from aol.core.job import (
    COVERAGE_VALUES,
    AngleNote,
    AngleResult,
    CoverageRating,
    JobState,
    ResearchTask,
    VerifyResult,
)
from aol.core.notes import fixed_note, write_note
from aol.core.planner import make_plan
from aol.core.research import Progress, Researcher
from aol.core.slots import (
    HoldsReserve,
    SearchesStopped,
    Tools,
    check_subject,
    merge_questions,
    planner_context,
    read_slots,
    search_matches,
)
from aol.core.state import MAX_SUBAGENTS, JobRequest, Plan
from aol.core.writer import (
    MAX_FACTS,
    ReportParts,
    WriterInput,
    checked_sentences,
    cited_fact_ids,
    drop_sentences,
    render,
    write_report,
)
from aol.harness.models import ModelError, Models
from aol.mcp_server.contracts import ToolStatus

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


def placeholder_note(angle_id: str, result: AngleResult) -> AngleNote:
    """A note with no model behind it, shaped like the real one, so the graph runs without Ollama."""
    return AngleNote(
        angle_id=angle_id,
        title=angle_id,
        coverage=result["coverage"],
        takeaway=PLACEHOLDER,
        fact_ids=list(result["fact_ids"]),
        inferences=[],
        gaps=list(result.get("open_questions", [])),
        by="code",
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
        What goes wrong becomes a flag and the planner gets less context, except the daily search limit:
        with no searches left research cannot run, so the job fails here, before planning."""
        if self.models is None:
            return {}
        request = JobRequest.model_validate(state["request"])
        flags: list[str] = []
        matches: list[dict[str, str]] = []
        if self.tools is not None:
            try:
                matches, flag = await search_matches(self.tools, request.question)
            except SearchesStopped as exc:
                return {"error": f"no searches left: {exc}"}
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
            if task["round"] > 1 and isinstance(self.tools, HoldsReserve):
                self.tools.release_reserve()  # the gap round may spend what round 1 had to leave
            async with self._angle_slots:  # a few angles at a time: the local model answers one call at once
                result, flags = await Researcher(self.models, self.tools, self.progress).run(task)
            return {"angles": {result["angle_id"]: result}, "flags": flags}
        angle_id = task["angle"]["id"]
        result = AngleResult(
            angle_id=angle_id, round=task["round"], coverage="pending", fact_ids=[], summary=PLACEHOLDER
        )
        return {"angles": {angle_id: result}}

    async def rate_coverage(self, state: JobState) -> tuple[dict[str, CoverageRating], list[str]]:
        """The `check_coverage` tool rates each angle from its saved facts (Jev, against the done-when test)
        and lists the key questions still open. Returns angle id -> rating, and flags. An angle the check
        fails on keeps its rating ("pending") and gets a flag: a broken check never forces a gap round.
        Placeholder without models and tools: every angle is answered."""
        angles = state.get("angles", {})
        if self.models is None or self.tools is None:
            return {i: CoverageRating(coverage="answered", open_questions=[]) for i in angles}, []
        briefs = {sa.id: sa for sa in Plan.model_validate(state.get("plan")).subagents}
        tools = self.tools

        async def rate(angle_id: str) -> tuple[str, CoverageRating | None, str | None]:
            brief = briefs.get(angle_id)
            if brief is None:
                return angle_id, None, f"coverage: {angle_id} is not in the plan"
            result = await tools.call(
                "check_coverage",
                {
                    "objective": brief.objective,
                    "done_when": brief.done_when,
                    "key_questions": brief.key_questions,
                    "fact_ids": angles[angle_id]["fact_ids"],
                },
            )
            if result.status is not ToolStatus.OK:
                return angle_id, None, f"coverage: {angle_id}: {result.error or result.status.value}"
            if not result.data or result.data.get("coverage") not in COVERAGE_VALUES:
                return angle_id, None, f"coverage: {angle_id}: no rating in the tool's answer"
            rating = CoverageRating(
                coverage=result.data["coverage"], open_questions=list(result.data["open_questions"])
            )
            return angle_id, rating, None

        ratings: dict[str, CoverageRating] = {}
        flags: list[str] = []
        for angle_id, rating, flag in await asyncio.gather(*(rate(i) for i in angles)):
            if rating is not None:
                ratings[angle_id] = rating
                if self.progress is not None:
                    still = (
                        f"; open: {'; '.join(rating['open_questions'])}" if rating["open_questions"] else ""
                    )
                    self.progress(f"{angle_id}: coverage {rating['coverage']}{still}")
            if flag:
                flags.append(flag)
        return ratings, flags

    async def angle_notes(self, state: JobState) -> dict[str, Any]:
        """Per angle: takeaway, cited facts, inferences, gaps (core/notes.py). Facts come back through the
        `read_facts` tool. Never fails the job: a broken read or model call gives a fixed note and a flag.
        Placeholder without models and tools."""
        angles = state.get("angles", {})
        plan = state.get("plan")
        if self.models is None or self.tools is None or plan is None:
            return {"notes": {i: placeholder_note(i, a) for i, a in angles.items()}}
        briefs = {sa.id: sa for sa in Plan.model_validate(plan).subagents}
        models, tools = self.models, self.tools

        async def note_for(angle_id: str) -> tuple[AngleNote | None, list[str]]:
            brief, result = briefs.get(angle_id), angles[angle_id]
            if brief is None:
                return None, [f"angle notes: {angle_id} is not in the plan"]
            if not result["fact_ids"]:
                return fixed_note(brief, result, []), []
            read = await tools.call("read_facts", {"fact_ids": result["fact_ids"]})
            if read.status is not ToolStatus.OK or not read.data:
                flag = f"angle notes: {angle_id}: facts unreadable: {read.error or read.status.value}"
                return fixed_note(brief, result, result["fact_ids"]), [flag]
            async with self._angle_slots or asyncio.Semaphore(1):
                return await write_note(models, brief, result, read.data["facts"])

        notes: dict[str, AngleNote] = {}
        flags: list[str] = []
        for angle_id, (note, note_flags) in zip(
            angles, await asyncio.gather(*(note_for(i) for i in angles)), strict=True
        ):
            flags += note_flags
            if note is not None:
                notes[angle_id] = note
                if self.progress is not None:
                    self.progress(
                        f"{angle_id}: note: {len(note['fact_ids'])} facts cited, "
                        f"{len(note['inferences'])} inferences, {len(note['gaps'])} gaps"
                    )
        return {"notes": notes, "flags": flags}

    async def write(self, state: JobState) -> dict[str, Any]:
        """The writer (core/writer.py), from the angle notes only (FR9). Facts come back through `read_facts`.
        Never fails the job: unreadable facts or a model failure give a report from the notes and a flag.
        Placeholder without models and tools."""
        notes = state.get("notes", {})
        plan_json = state.get("plan")
        if self.models is None or self.tools is None or plan_json is None:
            return {"report": f"Report {PLACEHOLDER}: {len(notes)} angle(s) researched."}
        plan = Plan.model_validate(plan_json)
        request = JobRequest.model_validate(state["request"])
        flags: list[str] = []
        facts: list[dict[str, Any]] = []
        fact_ids = cited_fact_ids(notes)[:MAX_FACTS]
        if fact_ids:
            read = await self.tools.call("read_facts", {"fact_ids": fact_ids, "with_quotes": True})
            if read.status is ToolStatus.OK and read.data:
                facts = list(read.data["facts"])
            else:
                flags.append(f"writer: facts unreadable: {read.error or read.status.value}")
        given = WriterInput(
            goal=plan.brief.goal,
            subject=plan.brief.subject,
            synthesis_questions=plan.synthesis_questions,
            assumptions=[] if request.human_in_loop else plan.assumptions,
            notes=notes,
            facts=facts,
            report_format=request.report_format,
            max_output_tokens=get_settings().aol_writer_max_output_tokens,
        )
        report, parts, write_flags = await write_report(self.models, given)
        return {"report": report, "report_parts": parts.to_json(), "flags": flags + write_flags}

    async def check_sentences(self, state: JobState) -> VerifyResult:
        """Every factual sentence and inference is checked against the quotes it cites (`verify_sentences`:
        citations and numbers in code, then the judge). Failing sentences are removed, listed in the report
        with why, and the report is rendered again. Recommendations are advice and are not checked.
        A broken check keeps the report as written, marked not verified, with a flag."""
        data = state.get("report_parts")
        if self.tools is None or not data:
            return VerifyResult(needs_rewrite=False, removed_share=0.0)
        parts = ReportParts.from_json(data)
        sentences = checked_sentences(parts)
        if not sentences:
            return VerifyResult(needs_rewrite=False, removed_share=0.0)
        payload = [
            {"id": i, "text": s.text, "fact_ids": s.fact_ids, "kind": k} for i, (s, k) in sentences.items()
        ]
        args: dict[str, Any] = {"sentences": payload}
        if state.get("plan"):
            brief = Plan.model_validate(state["plan"]).brief
            args |= {"goal": brief.goal, "subject": brief.subject}
        result = await self.tools.call("verify_sentences", args)
        if result.status is not ToolStatus.OK:
            flag = f"verify: sentences not checked: {result.error or result.status.value}"
            return VerifyResult(needs_rewrite=False, removed_share=0.0, flags=[flag])
        verdicts = {str(r["id"]): r for r in result.data["results"]}
        removed = {i for i, r in verdicts.items() if r["verdict"] != "kept"}
        parts = drop_sentences(parts, sentences, removed, verdicts)
        parts.verified = bool(result.data.get("judged", True))
        flags = (
            [] if parts.verified else ["verify: the judge was down; only citations and numbers were checked"]
        )
        facts = await self._facts_for(parts)
        request = JobRequest.model_validate(state["request"])
        if self.progress is not None:
            self.progress(f"verify: {len(sentences) - len(removed)} of {len(sentences)} sentences kept")
        return VerifyResult(
            needs_rewrite=False,
            removed_share=len(removed) / len(sentences),
            report=render(parts, facts, request.report_format),
            report_parts=parts.to_json(),
            flags=flags,
        )

    async def _facts_for(self, parts: ReportParts) -> dict[str, dict[str, Any]]:
        """The cited facts with their quotes, for rendering (empty if they cannot be read)."""
        if self.tools is None or not (fact_ids := parts.fact_ids()):
            return {}
        read = await self.tools.call("read_facts", {"fact_ids": fact_ids, "with_quotes": True})
        if read.status is not ToolStatus.OK or not read.data:
            return {}
        return {str(f["id"]): f for f in read.data["facts"]}

    async def brief_served(self, state: JobState) -> bool:
        """Day 8: Jev (Score) checks the report serves the goal."""
        return True

    async def save(self, state: JobState) -> dict[str, Any]:
        """Day 8: save report, sentences, citations and memory."""
        return {}
