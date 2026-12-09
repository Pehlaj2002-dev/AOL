"""Plan and job state models. The planner's JSON output must validate against `Plan`."""

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from aol.core.regions import country_name

Depth = Literal["quick", "standard", "deep"]
ReportFormat = Literal["markdown", "text"]  # markdown: headings, lists, links; text: plain prose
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

    @model_validator(mode="after")
    def _default_is_an_option(self) -> "UserQuestion":
        if self.default not in self.options:
            raise ValueError(f"default '{self.default}' is not one of the options")
        return self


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
        served = {s for sa in self.subagents for s in sa.serves}
        unserved = [f for f in self.brief.required_findings if f not in served]
        if unserved:
            raise ValueError(
                f"no subagent serves these required findings: {unserved}. Fix it without adding a "
                "subagent: add each finding to the `serves` list of the closest existing subagent and add a "
                "key question for it. Do not remove a finding: each one is part of what the user asked"
            )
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


MAX_QUESTION_CHARS = 2000
_DATE_FORMATS = {4: "%Y", 7: "%Y-%m", 10: "%Y-%m-%d"}


class JobRequest(BaseModel):
    """One research request. Every entry point (CLI now, API later) builds this, so checks live here."""

    question: str = Field(min_length=3, max_length=MAX_QUESTION_CHARS)
    human_in_loop: bool = False
    depth: Depth = "standard"
    time_range: str | None = Field(
        default=None,
        description="Start of the time range: YYYY, YYYY-MM or YYYY-MM-DD, not in the future",
    )
    region: str | None = Field(
        default=None,
        description="Country the research focuses on, stored as its standard English name, e.g. Pakistan",
    )
    context: dict[str, object] = Field(default_factory=dict)
    report_format: ReportFormat = Field(
        default="markdown",
        description="How the report is written: markdown (headings, lists, links) or text (plain prose)",
    )

    @field_validator("question", mode="before")
    @classmethod
    def _strip_question(cls, value: object) -> object:
        return " ".join(value.split()) if isinstance(value, str) else value

    @field_validator("depth", "report_format", mode="before")
    @classmethod
    def _lowercase_depth(cls, value: object) -> object:
        return value.strip().lower() if isinstance(value, str) else value

    @field_validator("time_range")
    @classmethod
    def _check_time_range(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        fmt = _DATE_FORMATS.get(len(value))
        try:
            if fmt is None:
                raise ValueError
            start = datetime.strptime(value, fmt).date()
        except ValueError:
            raise ValueError(
                f"{value!r} is not a date; use YYYY, YYYY-MM or YYYY-MM-DD, e.g. 2025-12"
            ) from None
        if start > date.today():
            raise ValueError(f"{value} is in the future")
        return value

    @field_validator("region")
    @classmethod
    def _normalise_region(cls, value: str | None) -> str | None:
        if value is None:
            return None
        name = country_name(value)
        if name is None:
            raise ValueError(f"{value.strip()!r} is not a known country; use a country name, e.g. Pakistan")
        return name
