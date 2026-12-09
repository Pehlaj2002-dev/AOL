"""Angle recall and precision, with a fake grader. Offline."""

from typing import Any

from pydantic import BaseModel

from aol.evals.scorers import score_angles
from aol.harness.prompts import Prompt
from tests.fake_model import FakeModels


class Grader(FakeModels):
    """Answers each ideal angle with a fixed match list."""

    def __init__(self, by_ideal: dict[str, list[dict[str, Any]]]) -> None:
        super().__init__()
        self.by_ideal = by_ideal

    async def complete_json(self, prompt: Prompt, schema: type[BaseModel], **kw: Any) -> Any:  # type: ignore[override]
        return schema.model_validate({"angles": self.by_ideal[kw["values"]["ideal"]]})


async def test_recall_counts_only_same_subject_answers_and_precision_finds_extra_angles() -> None:
    planned = [{"title": "Prices"}, {"title": "Industry trends"}, {"title": "Regional pricing"}]
    grader = Grader(
        {
            "Plan prices": [{"n": 1, "subject": "the API", "same_subject": True, "answers": True}],
            "Company plants": [{"n": 2, "subject": "the industry", "same_subject": False, "answers": True}],
        }
    )
    score = await score_angles(grader, "q", ["Plan prices", "Company plants"], planned)
    assert (score.recall, round(score.precision, 2)) == (0.5, 0.33)
    assert score.missed == ["Company plants"]
    assert score.extra == ["Industry trends", "Regional pricing"]
