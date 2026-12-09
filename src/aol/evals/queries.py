"""The eval query set (`evals/queries.yaml`), loaded and checked.

The set is the yardstick for every prompt and model change (AGENTS.md rule 5), so its shape is checked in
code: unique ids, 15 queries, 5 of them local Pakistani topics, ideal angles sized to the depth.
"""

from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field, TypeAdapter, model_validator

QUERIES_FILE = Path(__file__).resolve().parents[3] / "evals" / "queries.yaml"
QUERY_COUNT = 15
LOCAL_COUNT = 5
ANGLES_FOR_DEPTH = {"quick": (3, 3), "standard": (4, 5), "deep": (5, 6)}


class EvalQuery(BaseModel):
    """One eval question and the angles a careful human researcher would cover."""

    id: str = Field(pattern=r"^q\d{2}$")
    question: str = Field(min_length=10)
    depth: Literal["quick", "standard", "deep"]
    local: bool
    ideal_angles: list[str]

    @model_validator(mode="after")
    def _angles_fit_depth(self) -> "EvalQuery":
        low, high = ANGLES_FOR_DEPTH[self.depth]
        if not low <= len(self.ideal_angles) <= high:
            raise ValueError(f"{self.id}: {self.depth} needs {low}-{high} ideal angles")
        if len(set(self.ideal_angles)) != len(self.ideal_angles):
            raise ValueError(f"{self.id}: repeated ideal angle")
        return self


def check_set(queries: list[EvalQuery]) -> list[EvalQuery]:
    """Raise ValueError if the set breaks its rules; return it unchanged."""
    ids = [q.id for q in queries]
    if len(set(ids)) != len(ids):
        raise ValueError("eval query ids must be unique")
    if len(queries) != QUERY_COUNT:
        raise ValueError(f"the eval set has {len(queries)} queries, expected {QUERY_COUNT}")
    local = sum(q.local for q in queries)
    if local != LOCAL_COUNT:
        raise ValueError(f"the eval set has {local} local queries, expected {LOCAL_COUNT}")
    return queries


def load_queries(path: Path = QUERIES_FILE) -> list[EvalQuery]:
    """The eval set from YAML, validated."""
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    return check_set(TypeAdapter(list[EvalQuery]).validate_python(raw))
