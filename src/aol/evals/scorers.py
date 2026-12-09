"""Eval scorers. Angle recall (PRD §7: >= 80%) and angle precision.

Matched by the text model, one call per ideal angle (prompts/eval_angle_match.md). For each planned angle it
must first write down what that angle researches, then say whether that is the question's subject and
whether the angle answers the ideal one. Asked as plain yes/no questions (a Jev Choice per angle, then a
Noul or Score per pair), both models matched almost anything: 98% recall on plans a human scored near
60%, and an industry-wide angle scored 4/5 against "the named company's business lines" (Dec 9).

- recall: share of ideal angles some planned angle answers
- precision: share of planned angles that answer some ideal angle (extra, unasked-for angles lower it)
"""

from dataclasses import dataclass, field

from pydantic import BaseModel

from aol.harness.models import Models
from aol.harness.prompts import load_prompt


class AngleMatch(BaseModel):
    n: int
    subject: str
    same_subject: bool
    answers: bool


class AngleMatches(BaseModel):
    angles: list[AngleMatch]


@dataclass
class AngleScore:
    recall: float
    precision: float
    missed: list[str] = field(default_factory=list)  # ideal angles no planned angle answers
    extra: list[str] = field(default_factory=list)  # planned angle titles that answer no ideal angle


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
    listing = "\n".join(f"{n}. {angle_text(a)}" for n, a in enumerate(planned, start=1))
    matched: set[tuple[int, int]] = set()
    for i, ideal_angle in enumerate(ideal):
        answer = await models.complete_json(
            load_prompt("eval_angle_match"),
            AngleMatches,
            values={"question": question, "ideal": ideal_angle, "planned": listing},
        )
        for match in answer.angles:
            if match.same_subject and match.answers and 1 <= match.n <= len(planned):
                matched.add((i, match.n - 1))
    covered = {i for i, _ in matched}
    useful = {j for _, j in matched}
    return AngleScore(
        recall=len(covered) / len(ideal),
        precision=len(useful) / len(planned),
        missed=[a for i, a in enumerate(ideal) if i not in covered],
        extra=[str(a.get("title", "")) for j, a in enumerate(planned) if j not in useful],
    )
