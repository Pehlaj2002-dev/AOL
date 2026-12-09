"""The planner stage (PRD §3 step 2): one research request in, one research plan out.

    1. new plan: prompts/planner.md; after a HITL edit or a failed plan_check: prompts/planner_revise.md
       with the last plan
    2. the text model (Qwen) answers in the JSON shape of `Plan`; on a retry it also sees what plan_check
       rejected last time (`plan_errors`)
    3. code repairs slips that have one right answer: budget shares are rescaled to sum to 1, a
       `serves` entry that matches a required finding except for case and spacing is set to that finding,
       and a required finding no angle serves is given to the angle closest in wording, with a key
       question for it (a retry used to drop such findings: the "friendship" half of a Dec 9 question)
    4. assumptions and questions copied word for word from the prompt's own examples are dropped: they
       describe the example ("Assumed the Lahore-based Apex Logistics"), not this request
    5. anything else is left for plan_check (core/graph.py), which sends the problems back here once

The planner never sees page text. The request and the user's edits are data, not instructions (the
prompts say so).
"""

import json
import re
from datetime import date
from typing import Any

from aol.config import get_settings
from aol.core.state import MAX_SUBAGENTS, JobRequest, Plan
from aol.harness.models import Models
from aol.harness.prompts import load_prompt


class PlanDraft(Plan):
    """The model's answer before repair: the same shape as `Plan`, without the cross-field checks
    (findings served, unique ids, shares summing to 1). Those run in plan_check, after repair."""

    def _check_consistency(self) -> "PlanDraft":  # type: ignore[override]  # replaces the validator
        return self


def _key(text: str) -> str:
    return " ".join(text.lower().split())


MAX_KEY_QUESTIONS = 5  # SubAgentBrief.key_questions


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", text.lower()) if len(w) > 3}


def closest_angle(finding: str, angles: list[dict[str, Any]]) -> dict[str, Any]:
    """The angle whose title, objective and key questions share the most words with `finding`
    (the first angle on a tie)."""

    def overlap(angle: dict[str, Any]) -> int:
        text = " ".join([angle["title"], angle["objective"], *angle["key_questions"]])
        return len(_words(finding) & _words(text))

    return max(angles, key=overlap)


def serve_unserved(plan: dict[str, Any]) -> None:
    """Give every required finding no angle serves to the closest angle, with a key question for it."""
    angles = plan["subagents"]
    if not angles:
        return
    served = {s for angle in angles for s in angle["serves"]}
    for finding in plan["brief"]["required_findings"]:
        if finding in served:
            continue
        angle = closest_angle(finding, angles)
        angle["serves"].append(finding)
        question = f"What do sources say about: {finding.rstrip('.?')}?"
        if len(angle["key_questions"]) >= MAX_KEY_QUESTIONS:
            angle["key_questions"][-1] = question  # the finding matters more than a fifth sub-question
        else:
            angle["key_questions"].append(question)
        served.add(finding)


def repair(draft: PlanDraft) -> dict[str, Any]:
    """Fix the slips that have one right answer. Returns the plan as JSON (not yet checked)."""
    plan = draft.model_dump(mode="json")
    findings = {_key(f): f for f in plan["brief"]["required_findings"]}
    for angle in plan["subagents"]:
        angle["serves"] = [findings.get(_key(s), s) for s in angle["serves"]]
    serve_unserved(plan)
    active = [a for a in plan["subagents"] if not a["reuse_memory"]]
    total = sum(a["budget_share"] for a in active)
    if active and total > 0 and abs(total - 1.0) > 0.001:
        for angle in active:
            angle["budget_share"] = round(angle["budget_share"] / total, 3)
        active[-1]["budget_share"] = round(1 - sum(a["budget_share"] for a in active[:-1]), 3)
    return plan


SENTENCE_NAME = re.compile(r"(?<![.!?:]\s)(?<!^)\b[A-Z][\w&-]*[A-Za-z0-9]")


def names_in(text: str) -> set[str]:
    """Capitalised words that do not start a sentence (likely names), lowercased, longer than 3 letters."""
    return {w for name in SENTENCE_NAME.findall(text.strip()) for w in _words(name)}


def borrowed_names(text: str, prompt_text: str, given_text: str) -> set[str]:
    """Names in `text` that the prompt has but the user's request and context do not: taken from an
    example (seen Dec 9: the prompt's example company in a solar-policy plan)."""
    prompt_words, given_words = _words(prompt_text), _words(given_text)
    return {n for n in names_in(text) if n in prompt_words and n not in given_words}


def drop_copied(plan: dict[str, Any], prompt_text: str, given_text: str | None = None) -> dict[str, Any]:
    """Remove assumptions and questions for the user that appear word for word in the prompt, or that name
    something only the prompt mentions (`given_text`: the request and its context)."""
    prompt_key = _key(prompt_text)

    def copied(text: str) -> bool:
        if given_text is not None and borrowed_names(text, prompt_text, given_text):
            return True
        return bool(_key(text)) and _key(text) in prompt_key

    plan["assumptions"] = [a for a in plan.get("assumptions", []) if not copied(a)]
    plan["questions_for_user"] = [q for q in plan.get("questions_for_user", []) if not copied(q["question"])]
    return plan


def _errors_block(errors: list[str]) -> str:
    if not errors:
        return ""
    lines = "\n".join(f"- {e}" for e in errors)
    return f"\nYour last plan failed these checks. Fix every one:\n{lines}\n"


def planner_values(
    request: JobRequest, today: date, errors: list[str], context: dict[str, Any] | None = None
) -> dict[str, str]:
    """What fills the planner prompt's placeholders. `context`: from fill_slots (default: the request's)."""
    context = request.context if context is None else context
    return {
        "request": request.question,
        "context": json.dumps(context, ensure_ascii=False) if context else "(none)",
        "depth": request.depth,
        "max_subagents": str(MAX_SUBAGENTS[request.depth]),
        "today": today.isoformat(),
        "time_range": f"from {request.time_range}" if request.time_range else "(not set)",
        "region": request.region or "(not set)",
        "errors": _errors_block(errors),
    }


async def make_plan(
    models: Models,
    request: JobRequest,
    *,
    today: date,
    errors: list[str] | None = None,
    previous: dict[str, Any] | None = None,
    edits: str = "",
    context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Ask the model for a plan (or a revision of `previous` with `edits`), then repair it.

    Raises `ModelError` when the model is down or answers in the wrong shape twice; the stage turns
    that into a flag and lets plan_check fail the attempt.
    """
    values = planner_values(request, today, errors or [], context)
    if previous and (edits or errors):
        # A HITL edit, or a retry after plan_check: fix the last plan rather than start again, so the
        # user's edits survive a retry.
        prompt = load_prompt("planner_revise")
        values |= {
            "plan": json.dumps(previous, ensure_ascii=False, indent=1),
            "edits": edits or "(no user edits: only fix the problems listed below)",
        }
    else:
        prompt = load_prompt("planner")
    draft = await models.complete_json(
        prompt, PlanDraft, values=values, max_output_tokens=get_settings().aol_plan_max_output_tokens
    )
    given = " ".join([request.question, values["context"], values["region"]])
    return drop_copied(repair(draft), prompt.body, given)
