"""A fake model for stage and graph tests: scripted answers, no Ollama."""

from typing import Any, TypeVar

from pydantic import BaseModel

from aol.harness.models import Decision, ModelOutputInvalid, Question
from aol.harness.prompts import Prompt

T = TypeVar("T", bound=BaseModel)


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

    async def decide(self, state: str, questions: dict[str, Question]) -> dict[str, Decision]:
        self.questions.append(questions)
        self.states.append(state)
        out: dict[str, Decision] = {}
        for qid, question in questions.items():
            first = next(iter(question.options()))
            default = "5" if first == "0" else ("true" if first == "true" else first)
            out[qid] = self.decisions.get(qid, Decision(default, 1.0, 1.0, "fake"))
        return out
