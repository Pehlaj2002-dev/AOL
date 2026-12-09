"""What the research graph carries from stage to stage (LangGraph state) for one job.

Values are plain JSON-like data (dicts, lists, strings) so the Postgres checkpointer can save them after
every stage; the Pydantic models in state.py check them where they are made (e.g. `Plan` in plan_check).
"""

from typing import Annotated, Any, Literal, NotRequired, TypedDict, get_args

# jobs.status in the database (FR2)
JobStatus = Literal[
    "planning", "awaiting_confirmation", "researching", "writing", "verifying", "done", "failed"
]
Coverage = Literal["pending", "answered", "thin", "conflicting", "empty"]
COVERAGE_VALUES: frozenset[str] = frozenset(get_args(Coverage)) - {"pending"}
NEEDS_GAP_ROUND: frozenset[str] = frozenset({"thin", "conflicting", "empty"})
MAX_PLAN_ATTEMPTS = 2  # the planner's first try, plus one retry with the errors (FR3)
MAX_REMOVED_SHARE = 0.2  # more removed sentences than this flags the report (FR11)


class AngleResult(TypedDict):
    """One sub-agent's output for its angle."""

    angle_id: str
    round: int  # 1 = first round, 2 = the one extra gap round
    coverage: Coverage
    fact_ids: list[str]
    summary: str
    open_questions: NotRequired[list[str]]  # key questions the facts do not answer yet (coverage check)
    searches_stopped: NotRequired[str]  # why no search works for the rest of the job (daily limit)


class CoverageRating(TypedDict):
    """The coverage check's answer for one angle."""

    coverage: Coverage
    open_questions: list[str]


class NoteInference(TypedDict):
    """A conclusion drawn from facts, with the facts it rests on (never zero)."""

    text: str
    fact_ids: list[str]


class AngleNote(TypedDict):
    """What the writer gets for one angle (PRD step 7). Fact ids are store ids, all from this angle."""

    angle_id: str
    title: str
    coverage: Coverage
    takeaway: str  # empty when no model wrote one (no facts, or the model failed)
    fact_ids: list[str]  # the facts the takeaway rests on; the writer cites these
    inferences: list[NoteInference]
    gaps: list[str]  # open key questions first, then what the note says is missing
    by: Literal["model", "code"]  # "code": a fixed note (no facts, no model, or the model failed)


class ResearchTask(TypedDict):
    """What one parallel copy of the research stage gets (sent with LangGraph's `Send`)."""

    job_id: str
    angle: dict[str, Any]  # a SubAgentBrief, as JSON
    round: int
    gap: str  # for round 2: what was missing; empty in round 1
    depth: NotRequired[str]  # the job's depth: the angle gets its budget_share of it
    goal: NotRequired[str]  # the report's goal, for context
    previous_fact_ids: NotRequired[list[str]]  # round 2: kept, so the gap round adds to round 1
    previous_summary: NotRequired[str]
    open_questions: NotRequired[list[str]]  # round 2: the key questions still unanswered
    started_at: NotRequired[str]  # the job's start (ISO): memory leaves out facts saved since
    allowance: NotRequired[dict[str, int]]  # searches and pages this angle may use (harness/budget.py)


class Review(TypedDict):
    """The user's answer at the HITL pause."""

    action: Literal["confirm", "edit"]
    edits: NotRequired[str]


class VerifyResult(TypedDict):
    needs_rewrite: bool
    removed_share: float
    report: NotRequired[str]  # rendered again without the removed sentences
    report_parts: NotRequired[dict[str, Any]]
    flags: NotRequired[list[str]]


def merge_angles(old: dict[str, AngleResult], new: dict[str, AngleResult]) -> dict[str, AngleResult]:
    """Parallel research copies each return their own angle; keep all of them (a later round wins)."""
    return {**old, **new}


def add_flags(old: list[str], new: list[str]) -> list[str]:
    return [*old, *(flag for flag in new if flag not in old)]


class JobState(TypedDict):
    job_id: str
    request: dict[str, Any]  # JobRequest, as JSON
    status: NotRequired[JobStatus]
    started_at: NotRequired[str]  # ISO time fill_slots first ran: facts saved after it are this job's
    slots: NotRequired[dict[str, Any] | None]  # Slots, as JSON (fill_slots)
    entity_matches: NotRequired[list[dict[str, str]]]  # title, site, snippet from fill_slots' search
    plan: NotRequired[dict[str, Any] | None]  # Plan, as JSON
    plan_version: NotRequired[int]
    plan_attempts: NotRequired[int]
    plan_errors: NotRequired[list[str]]  # from plan_check, shown to the planner on its retry
    review: NotRequired[Review | None]
    angles: NotRequired[Annotated[dict[str, AngleResult], merge_angles]]
    gap_round: NotRequired[list[str]]  # angle ids to research again now (empty: no gap round)
    gap_round_used: NotRequired[bool]
    open_gaps: NotRequired[list[str]]  # angles still not answered after the gap round
    notes: NotRequired[dict[str, AngleNote]]  # angle id -> angle note
    report: NotRequired[str]  # rendered in the request's report_format
    report_parts: NotRequired[dict[str, Any]]  # the checked parts, fact ids per sentence (for verify)
    verify: NotRequired[VerifyResult]
    rewrite: NotRequired[bool]  # verify asked for the one rewrite
    rewrite_used: NotRequired[bool]
    flags: NotRequired[Annotated[list[str], add_flags]]
    error: NotRequired[str | None]
