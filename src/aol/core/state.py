"""Plan and job state models. The planner's JSON output must validate against `Plan`."""

from typing import Literal

from pydantic import BaseModel, Field, model_validator

Depth = Literal["quick", "standard", "deep"]
MAX_SUBAGENTS: dict[str, int] = {"quick": 3, "standard": 5, "deep": 8}


class Scope(BaseModel):
    time_range: str | None = None
    regions: list[str] = Field(default_factory=list)
    audience: str | None = None


class Brief(BaseModel):
    goal: str
    subject: str
    scope: Scope = Field(default_factory=Scope)
    required_findings: list[str] = Field(min_length=1, max_length=8)


class SearchHints(BaseModel):
    queries: list[str] = Field(min_length=1, max_length=4)
    preferred_sources: list[str] = Field(default_factory=list)


class SubAgentBrief(BaseModel):
    id: str = Field(pattern=r"^[a-z][a-z0-9_]{1,40}$")
    title: str
    objective: str
    serves: list[str] = Field(min_length=1)
    key_questions: list[str] = Field(min_length=1, max_length=5)
    done_when: str
    search_hints: SearchHints
    constraints: list[str] = Field(default_factory=list)
    freshness_days: int = Field(gt=0)
    budget_share: float = Field(gt=0, le=1)
    reuse_memory: bool = False


class UserQuestion(BaseModel):
    question: str
    why: str
    options: list[str] = Field(min_length=2, max_length=4)
    default: str


class Plan(BaseModel):
    brief: Brief
    subagents: list[SubAgentBrief] = Field(min_length=1)
    synthesis_questions: list[str] = Field(default_factory=list)
    questions_for_user: list[UserQuestion] = Field(default_factory=list, max_length=3)
    assumptions: list[str] = Field(default_factory=list)
    planning_notes: str = ""

    @model_validator(mode="after")
    def _check_consistency(self) -> "Plan":
        findings = set(self.brief.required_findings)
        for sa in self.subagents:
            unknown = [s for s in sa.serves if s not in findings]
            if unknown:
                raise ValueError(f"subagent {sa.id} serves unknown findings: {unknown}")
        ids = [sa.id for sa in self.subagents]
        if len(ids) != len(set(ids)):
            raise ValueError("duplicate subagent ids")
        active = [sa for sa in self.subagents if not sa.reuse_memory]
        total = sum(sa.budget_share for sa in active)
        if active and abs(total - 1.0) > 0.02:
            raise ValueError(f"budget_share of active subagents sums to {total:.2f}, expected 1.0")
        for q in self.questions_for_user:
            if q.default not in q.options:
                raise ValueError(f"default '{q.default}' is not one of the options")
        return self

    def check_depth(self, depth: Depth) -> None:
        limit = MAX_SUBAGENTS[depth]
        if len(self.subagents) > limit:
            raise ValueError(f"{len(self.subagents)} subagents exceed the {depth} limit of {limit}")


class JobRequest(BaseModel):
    question: str = Field(min_length=3)
    human_in_loop: bool = False
    depth: Depth = "standard"
    time_range: str | None = None
    region: str | None = Field(
        default=None,
        min_length=2,
        description="Name of the country the research focuses on, e.g. Pakistan",
    )
    context: dict[str, object] = Field(default_factory=dict)
