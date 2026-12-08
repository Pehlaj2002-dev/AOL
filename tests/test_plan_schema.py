import pytest
from pydantic import ValidationError

from aol.core.state import Plan


def _plan(**overrides: object) -> dict[str, object]:
    base: dict[str, object] = {
        "brief": {"goal": "Pitch", "subject": "Apex", "required_findings": ["Recent events"]},
        "subagents": [
            {
                "id": "recent_events",
                "title": "Recent news",
                "objective": "Find events since 2025-12",
                "serves": ["Recent events"],
                "key_questions": ["What was announced?"],
                "done_when": "Two dated events or confirmed none",
                "search_hints": {"queries": ['"Apex Logistics" 2026']},
                "freshness_days": 7,
                "budget_share": 1.0,
            }
        ],
    }
    base.update(overrides)
    return base


def test_valid_plan_parses() -> None:
    plan = Plan.model_validate(_plan())
    plan.check_depth("quick")


def test_unknown_finding_is_rejected() -> None:
    bad = _plan()
    bad["brief"] = {"goal": "Pitch", "subject": "Apex", "required_findings": ["Something else"]}
    with pytest.raises(ValidationError):
        Plan.model_validate(bad)


def test_every_required_finding_needs_an_angle() -> None:
    bad = _plan()
    bad["brief"]["required_findings"].append("Who decides on technology")
    with pytest.raises(ValidationError, match="no subagent serves"):
        Plan.model_validate(bad)


def test_default_must_be_an_option() -> None:
    bad = _plan(
        questions_for_user=[{"question": "Which?", "why": "x", "options": ["A", "B"], "default": "C"}]
    )
    with pytest.raises(ValidationError):
        Plan.model_validate(bad)
