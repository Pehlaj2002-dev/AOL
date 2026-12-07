from pathlib import Path

import pytest

from aol.harness.prompts import PROMPTS_DIR, load_prompt

PROMPT_FILES = sorted(
    p.stem for p in Path(PROMPTS_DIR).glob("*.md") if p.stem not in {"README", "planner_example"}
)


@pytest.mark.parametrize("name", PROMPT_FILES)
def test_every_prompt_has_a_valid_header(name: str) -> None:
    prompt = load_prompt(name)
    assert prompt.name == name
    assert prompt.version >= 1
    assert prompt.tier in {"cheap", "agent", "strong"}
    assert prompt.body
