"""A fake model for stage and graph tests: scripted answers, no Ollama."""

import hashlib
import math
import re
from typing import Any, TypeVar

from pydantic import BaseModel

from aol.harness.models import EMBED_DIMS, Decision, ModelOutputInvalid, Question
from aol.harness.prompts import Prompt

T = TypeVar("T", bound=BaseModel)


def word_vector(text: str) -> list[float]:
    """A unit vector of EMBED_DIMS from the text's lower-case words (offline stand-in for embeddings)."""
    vector = [0.0] * EMBED_DIMS
    for word in re.findall(r"[a-z0-9]+", text.lower()):
        vector[int(hashlib.md5(word.encode()).hexdigest(), 16) % EMBED_DIMS] += 1.0
    norm = math.sqrt(sum(x * x for x in vector)) or 1.0
    return [x / norm for x in vector]


class FakeModels:
    """`answers[prompt name]`: answers given in order (a dict is validated into the schema; an Exception is
    raised). `decisions[question id]`: what `decide` returns; unknown questions get "true"/first option/5."""

    def __init__(
        self,
        answers: dict[str, list[Any]] | None = None,
        decisions: dict[str, Decision] | None = None,
    ) -> None:
        self.answers = {name: list(items) for name, items in (answers or {}).items()}
        self.decisions = decisions or {}
        self.prompts: list[tuple[str, dict[str, str], dict[str, str]]] = []
        self.questions: list[dict[str, Question]] = []
        self.states: list[str] = []
        self.embedded: list[tuple[str, list[str]]] = []
        self.embed_error: Exception | None = None

    async def complete_json(
        self,
        prompt: Prompt,
        schema: type[T],
        values: dict[str, str] | None = None,
        untrusted: dict[str, str] | None = None,
        max_output_tokens: int | None = None,
    ) -> T:
        self.prompts.append((prompt.name, values or {}, untrusted or {}))
        queue = self.answers.get(prompt.name)
        if not queue:
            raise ModelOutputInvalid(f"FakeModels has no answer left for {prompt.name}")
        answer = queue.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return schema.model_validate(answer)

    async def embed(self, texts: list[str], kind: str = "document") -> list[list[float]]:
        """Bag-of-words vectors: texts sharing words are similar. `embed_error` makes every call fail."""
        self.embedded.append((kind, list(texts)))
        if self.embed_error is not None:
            raise self.embed_error
        return [word_vector(text) for text in texts]

    async def decide(self, state: str, questions: dict[str, Question]) -> dict[str, Decision]:
        self.questions.append(questions)
        self.states.append(state)
        out: dict[str, Decision] = {}
        for qid, question in questions.items():
            first = next(iter(question.options()))
            default = "5" if first == "0" else ("true" if first == "true" else first)
            out[qid] = self.decisions.get(qid, Decision(default, 1.0, 1.0, "fake"))
        return out
