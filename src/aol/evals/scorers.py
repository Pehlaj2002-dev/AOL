"""Eval scorers. Angle recall (PRD §7: >= 80%) and angle precision.

Two parts:
1. code: every name the question uses (a company, product, place) must appear in the plan's angles. If one
   is missing, the plan researches something else (seen Dec 9: "Research Packages Ltd ..." planned as the
   whole industry) and scores 0.
2. the text model, one call per ideal angle (prompts/eval_angle_match.md): for each planned angle, what it
   would find, then whether that answers the ideal angle.
Tried and dropped (Dec 9): Jev Choice / Noul / Score matched almost anything (98% recall on plans a human
scored near 60%); asking the text model for "same subject" made it compare angle titles with the question
and reject everything (0% on a plan with an angle named after the ideal one).

- recall: share of ideal angles some planned angle answers
- precision: share of planned angles that answer some ideal angle (extra, unasked-for angles lower it)
"""

import json
from dataclasses import dataclass, field

from pydantic import BaseModel

from aol.core.slots import names_in
from aol.harness.models import Models
from aol.harness.prompts import load_prompt


class AngleMatch(BaseModel):
    n: int
    finds: str
    answers: bool


class AngleMatches(BaseModel):
    angles: list[AngleMatch]


@dataclass
class AngleScore:
    recall: float
    precision: float
    missed: list[str] = field(default_factory=list)  # ideal angles no planned angle answers
    missing_names: list[str] = field(default_factory=list)  # names in the question no planned angle has
    extra: list[str] = field(default_factory=list)  # planned angle titles that answer no ideal angle


def missing_names(question: str, planned: list[dict[str, object]]) -> list[str]:
    """Names the question uses (capitalised words, not the first of a sentence) that no planned angle
    mentions anywhere: the plan researches something other than what the user named."""
    text = " ".join(json.dumps(a, ensure_ascii=False) for a in planned).lower()
    return sorted(n for n in names_in(question) if n not in text)


def angle_text(angle: dict[str, object]) -> str:
    questions = angle.get("key_questions") or []
    asks = "; ".join(str(q) for q in questions) if isinstance(questions, list) else ""
    return f"{angle.get('title', '')}: {angle.get('objective', '')} Key questions: {asks}"


async def score_angles(
    models: Models, question: str, ideal: list[str], planned: list[dict[str, object]]
) -> AngleScore:
    """Recall and precision of `planned` (plan sub-agents) against `ideal`. Raises ModelError."""
    if not ideal or not planned:
        return AngleScore(recall=0.0, precision=0.0, missed=list(ideal))
    lost = missing_names(question, planned)
    if lost:  # every angle is about something else: nothing it finds answers the question asked
        titles = [str(a.get("title", "")) for a in planned]
        return AngleScore(recall=0.0, precision=0.0, missed=list(ideal), extra=titles, missing_names=lost)
    listing = "\n".join(f"{n}. {angle_text(a)}" for n, a in enumerate(planned, start=1))
    matched: set[tuple[int, int]] = set()
    for i, ideal_angle in enumerate(ideal):
        answer = await models.complete_json(
            load_prompt("eval_angle_match"),
            AngleMatches,
            values={"question": question, "ideal": ideal_angle, "planned": listing},
        )
        for match in answer.angles:
            if match.answers and 1 <= match.n <= len(planned):
                matched.add((i, match.n - 1))
    covered = {i for i, _ in matched}
    useful = {j for _, j in matched}
    return AngleScore(
        recall=len(covered) / len(ideal),
        precision=len(useful) / len(planned),
        missed=[a for i, a in enumerate(ideal) if i not in covered],
        extra=[str(a.get("title", "")) for j, a in enumerate(planned) if j not in useful],
    )
