"""Load versioned prompts from prompts/*.md (front-matter header + body)."""

from dataclasses import dataclass
from pathlib import Path

import yaml

PROMPTS_DIR = Path(__file__).resolve().parents[3] / "prompts"


@dataclass(frozen=True)
class Prompt:
    name: str
    version: int
    tier: str
    body: str

    @property
    def ref(self) -> str:
        return f"{self.name}@v{self.version}"

    def render(self, **values: str) -> str:
        text = self.body
        for key, value in values.items():
            text = text.replace("{" + key + "}", value)
        return text


def load_prompt(name: str, directory: Path = PROMPTS_DIR) -> Prompt:
    raw = (directory / f"{name}.md").read_text(encoding="utf-8")
    if not raw.startswith("---\n"):
        raise ValueError(f"prompt {name} has no front-matter header")
    _, header, body = raw.split("---\n", 2)
    meta = yaml.safe_load(header)
    return Prompt(name=meta["name"], version=int(meta["version"]), tier=meta["tier"], body=body.strip())
