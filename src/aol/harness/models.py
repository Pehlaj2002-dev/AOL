"""Model adapter: the one place AOL talks to a model (AGENTS.md rule 1's exception).

Both models run locally in Ollama (docs/implementation-plan.md, "Models for this sprint"):

- `complete_json(prompt, Schema, ...)`: the text model (Qwen) answers in the exact JSON shape of a Pydantic
  model. The answer is checked; if it is wrong, the model sees the error once and tries again; a second wrong
  answer raises `ModelOutputInvalid`, and the stage decides what to do (one bad call never fails a job).
- `decide(state, questions)`: the decision model (Jev) answers typed questions (Noul yes/no, Choice, Score
  0-5) with probabilities and confidence. Answers below `AOL_MIN_CONFIDENCE` go to the text model instead.

Every call: untrusted text (page text, quotes) goes inside a `<page-…>` fence with a random tag per call so a
page cannot close it (ADR 0007), cut to `AOL_EXTRACT_MAX_INPUT_TOKENS`; output is capped at
`AOL_MAX_OUTPUT_TOKENS`; the context window is sized to the prompt; and the call is traced (FR12).
"""

import contextvars
import json
import secrets
import time
from dataclasses import dataclass, field
from pathlib import Path
from types import TracebackType
from typing import Any, Literal, Protocol, Self, TypeVar

import httpx
from pydantic import BaseModel, ValidationError, create_model

from aol.config import Settings, get_settings
from aol.harness.model_lock import ModelBusy, ModelLock
from aol.harness.prompts import Prompt, load_prompt
from aol.harness.tracing import Tracer
from aol.mcp_server.untrusted import strip_invisible

T = TypeVar("T", bound=BaseModel)

CHARS_PER_TOKEN = 3  # a cautious estimate for sizing; Ollama reports the real counts after the call
MIN_CONTEXT = 4096
MAX_CONTEXT = 32768  # qwen3:8b handles 40K; more context also means more memory
CONTEXT_MARGIN = 512
CUT_MARKER = "\n[… page text cut here to fit the model …]"
SCORE_LEVELS = 6  # Jev's Score questions always have levels 0-5
WAIT_NOTE_S = 5.0  # a longer wait for the model lock is shown in the trace
EMBED_DIMS = 1024  # qwen3-embedding:0.6b; fact_embeddings.embedding is vector(1024)
# qwen3-embedding works best with an instruction on the query side only; saved facts are embedded as they are
EMBED_QUERY_INSTRUCTION = "Instruct: Given a research question, retrieve facts that help answer it\nQuery: "
EmbedKind = Literal["query", "document"]


class ModelError(Exception):
    """A model call that could not give a usable answer. The message says what to do."""


class ModelUnavailable(ModelError):
    """Ollama is not running, the model is not downloaded, or the call timed out."""


class ModelOutputInvalid(ModelError):
    """The model's answer did not match the schema, even after one retry with the error."""


# ---- typed questions for the decision model ----


@dataclass(frozen=True)
class Noul:
    """A yes/no statement. Answer: "true" or "false", with the probability of true."""

    instructions: str
    true: str = "Yes."
    false: str = "No."

    def to_json(self) -> dict[str, Any]:
        return {
            "type": "noul",
            "instructions": self.instructions,
            "criteria": {"true": self.true, "false": self.false},
        }

    def options(self) -> dict[str, str]:
        return {"true": self.true, "false": self.false}


@dataclass(frozen=True)
class Choice:
    """Pick one of named options (no order). Answer: the option's name."""

    instructions: str
    choices: dict[str, str]  # name -> what it means

    def to_json(self) -> dict[str, Any]:
        return {"type": "choice", "instructions": self.instructions, "criteria": dict(self.choices)}

    def options(self) -> dict[str, str]:
        return dict(self.choices)


@dataclass(frozen=True)
class Score:
    """An ordered 0-5 rubric: exactly 6 levels, worst first. Answer: a score from 0 to 5."""

    instructions: str
    levels: tuple[str, ...]

    def __post_init__(self) -> None:
        if len(self.levels) != SCORE_LEVELS:
            raise ValueError(f"a Score question needs exactly {SCORE_LEVELS} levels, got {len(self.levels)}")

    def to_json(self) -> dict[str, Any]:
        return {"type": "score", "instructions": self.instructions, "criteria": list(self.levels)}

    def options(self) -> dict[str, str]:
        return {str(n): level for n, level in enumerate(self.levels)}


Question = Noul | Choice | Score


@dataclass(frozen=True)
class Decision:
    """One answer.

    `value`: "true"/"false" (Noul), the option (Choice), or the nearest level "0"-"5" (Score).
    `number`: P(true), P(chosen option), or the score itself.
    `confidence`: None when the text model answered (it gives no calibrated confidence)."""

    value: str
    number: float
    confidence: float | None
    by: str

    @property
    def yes(self) -> bool:
        return self.value == "true"


# ---- what stages depend on (tests pass a fake) ----


class Models(Protocol):
    async def complete_json(
        self,
        prompt: Prompt,
        schema: type[T],
        values: dict[str, str] | None = None,
        untrusted: dict[str, str] | None = None,
        max_output_tokens: int | None = None,
    ) -> T: ...

    async def decide(self, state: str, questions: dict[str, Question]) -> dict[str, Decision]: ...

    async def embed(self, texts: list[str], kind: EmbedKind = "document") -> list[list[float]]: ...


@dataclass
class ModelCall:
    """One call, for the trace and later `agent_steps` (FR12)."""

    name: str  # prompt ref (planner@v1) or "decide"
    model: str
    status: str  # ok, retried, invalid, unavailable
    tokens_in: int = 0
    tokens_out: int = 0
    ms: int = 0
    detail: dict[str, Any] = field(default_factory=dict)


# ---- helpers ----


def cut_to_tokens(text: str, max_tokens: int) -> str:
    """Cut text to about `max_tokens` (estimated), marking the cut."""
    limit = max_tokens * CHARS_PER_TOKEN
    return text if len(text) <= limit else text[:limit].rstrip() + CUT_MARKER


def fence(body: str, untrusted: dict[str, str], max_tokens: int) -> str:
    """Fill untrusted values into the prompt inside a `<page-…>` fence a page cannot close (ADR 0007).

    The prompt marks where page text goes with `<page>` … `</page>`; each call gets a new random tag.
    Invisible characters are removed; the text is otherwise unchanged, so quotes still match the page.
    """
    tag = f"page-{secrets.token_hex(4)}"
    text = body.replace("<page>", f"<{tag}>").replace("</page>", f"</{tag}>")
    for key, value in untrusted.items():
        text = text.replace("{" + key + "}", cut_to_tokens(strip_invisible(value), max_tokens))
    return text


def context_size(prompt_chars: int, max_output_tokens: int, floor: int = MIN_CONTEXT) -> int:
    """Ollama's `num_ctx` for this call: room for the prompt and the answer, in steps of 2048, at least
    `floor` (AOL_NUM_CTX). Ollama reloads a model whenever num_ctx changes (1-5 s each time, measured
    Dec 9), so one fixed size that fits most calls avoids reloads; only a larger call asks for more."""
    needed = prompt_chars // CHARS_PER_TOKEN + max_output_tokens + CONTEXT_MARGIN
    rounded = -(-needed // 2048) * 2048
    return max(MIN_CONTEXT, floor, min(MAX_CONTEXT, rounded))


# Seconds the current call waited for the model lock. Each asyncio task has its own copy, so parallel angles
# do not mix their waits.
_WAITED: contextvars.ContextVar[float] = contextvars.ContextVar("model_lock_waited", default=0.0)

OLLAMA_TIMINGS = {"load_duration": "load_ms", "prompt_eval_duration": "read_ms", "eval_duration": "write_ms"}


def add_timings(call: ModelCall, reply: dict[str, Any]) -> None:
    """Where a call's time went, from Ollama's reply (nanoseconds): loading the model, reading the prompt,
    writing the answer. A long load means the model was swapped or reloaded (e.g. a new context size)."""
    for source, name in OLLAMA_TIMINGS.items():
        call.detail[name] = call.detail.get(name, 0) + int(reply.get(source, 0)) // 1_000_000


def validation_message(error: ValidationError) -> str:
    return "; ".join(
        f"{'.'.join(str(p) for p in e['loc']) or 'answer'}: {e['msg']}" for e in error.errors()[:10]
    )


# ---- the adapter ----


class ModelClient:
    """Talks to Ollama. Use as `async with ModelClient() as models:`."""

    def __init__(
        self,
        settings: Settings | None = None,
        tracer: Tracer | None = None,
        http: httpx.AsyncClient | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.tracer = tracer or Tracer()
        self._owns_http = http is None
        self.http = http or httpx.AsyncClient(timeout=self.settings.aol_model_timeout_s)
        lock_file = self.settings.aol_model_lock_file
        self.lock = ModelLock(Path(lock_file) if lock_file else None, self.settings.aol_model_wait_s)
        self.calls: list[ModelCall] = []

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None
    ) -> None:
        if self._owns_http:
            await self.http.aclose()

    # ---- text model ----

    async def complete_json(
        self,
        prompt: Prompt,
        schema: type[T],
        values: dict[str, str] | None = None,
        untrusted: dict[str, str] | None = None,
        max_output_tokens: int | None = None,
    ) -> T:
        """Ask the text model for an answer shaped like `schema`. One retry with the error, then
        `ModelOutputInvalid`. `untrusted`: page text and quotes, fenced and cut (ADR 0007).
        `max_output_tokens`: for long answers such as a plan; default AOL_MAX_OUTPUT_TOKENS."""
        s = self.settings
        out_tokens = max_output_tokens or s.aol_max_output_tokens
        text = prompt.render(**(values or {}))
        if untrusted:
            text = fence(text, untrusted, s.aol_extract_max_input_tokens)
        messages: list[dict[str, str]] = [{"role": "user", "content": text}]
        call = ModelCall(name=prompt.ref, model=s.aol_text_model, status="ok")
        started = time.perf_counter()
        try:
            for attempt in (1, 2):
                reply = await self._chat(messages, schema.model_json_schema(), len(text), out_tokens)
                call.tokens_in += int(reply.get("prompt_eval_count", 0))
                call.tokens_out += int(reply.get("eval_count", 0))
                add_timings(call, reply)
                content = str(reply.get("message", {}).get("content", ""))
                problem = (
                    "the answer was cut off at the output limit"
                    if reply.get("done_reason") == "length"
                    else ""
                )
                try:
                    if problem:
                        raise ValueError(problem)
                    return schema.model_validate_json(content)
                except (ValidationError, ValueError) as exc:
                    problem = validation_message(exc) if isinstance(exc, ValidationError) else str(exc)
                    if attempt == 2:
                        call.status = "invalid"
                        raise ModelOutputInvalid(
                            f"{prompt.ref}: the answer did not match {schema.__name__} "
                            f"after one retry: {problem}"
                        ) from None
                    call.status = "retried"
                    messages += [
                        {"role": "assistant", "content": content},
                        {
                            "role": "user",
                            "content": f"That answer is not valid: {problem}. "
                            "Reply again with only JSON that matches the required schema.",
                        },
                    ]
            raise AssertionError("unreachable")  # pragma: no cover
        except ModelUnavailable:
            call.status = "unavailable"
            raise
        finally:
            self._record(call, started)

    async def _chat(
        self, messages: list[dict[str, str]], schema: dict[str, Any], prompt_chars: int, out_tokens: int
    ) -> dict[str, Any]:
        s = self.settings
        body = {
            "model": s.aol_text_model,
            "messages": messages,
            "stream": False,
            "think": False,
            "format": schema,
            "keep_alive": s.aol_model_keep_alive,
            "options": {
                "temperature": 0,
                "num_predict": out_tokens,
                "num_ctx": context_size(prompt_chars, out_tokens, s.aol_num_ctx),
            },
        }
        return await self._post("/api/chat", body, s.aol_text_model)

    # ---- embedding model ----

    async def embed(self, texts: list[str], kind: EmbedKind = "document") -> list[list[float]]:
        """One vector per text (EMBED_DIMS long), from the local embedding model (memory, FR14).
        `query` adds the retrieval instruction; `document` (a fact to save) is embedded as it is."""
        s = self.settings
        inputs = [EMBED_QUERY_INSTRUCTION + t if kind == "query" else t for t in texts]
        call = ModelCall(name="embed", model=s.aol_embed_model, status="ok", detail={"texts": len(texts)})
        started = time.perf_counter()
        try:
            body = {"model": s.aol_embed_model, "input": inputs, "keep_alive": s.aol_model_keep_alive}
            data = await self._post("/api/embed", body, s.aol_embed_model)
            call.tokens_in = int(data.get("prompt_eval_count", 0))
            vectors = data.get("embeddings")
            if (
                not isinstance(vectors, list)
                or len(vectors) != len(texts)
                or any(not isinstance(v, list) or len(v) != EMBED_DIMS for v in vectors)
            ):
                call.status = "invalid"
                raise ModelOutputInvalid(
                    f"{s.aol_embed_model}: expected {len(texts)} vectors of {EMBED_DIMS} numbers"
                )
            return [[float(x) for x in v] for v in vectors]
        except ModelUnavailable:
            call.status = "unavailable"
            raise
        finally:
            self._record(call, started)

    # ---- decision model ----

    async def decide(self, state: str, questions: dict[str, Question]) -> dict[str, Decision]:
        """Ask the decision model typed questions about `state` (treated as untrusted text). Answers below
        `AOL_MIN_CONFIDENCE` are asked again of the text model, all in one call."""
        s = self.settings
        state = cut_to_tokens(strip_invisible(state), s.aol_extract_max_input_tokens)
        call = ModelCall(name="decide", model=s.aol_decision_model, status="ok")
        started = time.perf_counter()
        body = {
            "model": s.aol_decision_model,
            "state": state,
            "questions": {qid: q.to_json() for qid, q in questions.items()},
            "keep_alive": s.aol_model_keep_alive,
        }
        try:
            reply = await self._post("/v1/systemone", body, s.aol_decision_model)
        except ModelUnavailable:
            call.status = "unavailable"
            self._record(call, started)
            raise
        call.tokens_in = int(reply.get("usage", {}).get("input_tokens", 0))
        answers = {
            qid: self._read_decision(questions[qid], reply.get("answers", {}).get(qid)) for qid in questions
        }
        unsure = {
            qid: questions[qid]
            for qid, d in answers.items()
            if d is None or (d.confidence or 0) < s.aol_min_confidence
        }
        call.detail = {
            "answers": {k: v.value for k, v in answers.items() if v},
            "sent_to_text_model": sorted(unsure),
        }
        self._record(call, started)
        if unsure:
            answers |= await self._decide_with_text_model(state, unsure)
        return {qid: answer for qid, answer in answers.items() if answer is not None}

    def _read_decision(self, question: Question, raw: Any) -> Decision | None:
        """Turn Jev's answer into a Decision; None if it is missing or malformed."""
        model = self.settings.aol_decision_model
        if not isinstance(raw, dict):
            return None
        try:
            if isinstance(question, Noul):
                p = float(raw["noul"])
                return Decision("true" if p >= 0.5 else "false", p, abs(p - 0.5) * 2, model)
            probabilities = {str(k): float(v) for k, v in raw.get("probabilities", {}).items()}
            confidence = float(raw["confidence"])
            if isinstance(question, Choice):
                choice = str(raw["choice"])
                return Decision(choice, probabilities.get(choice, 0.0), confidence, model)
            score = float(raw["score"])
            return Decision(str(round(score)), score, confidence, model)
        except (KeyError, TypeError, ValueError):
            return None

    async def _decide_with_text_model(
        self, state: str, questions: dict[str, Question]
    ) -> dict[str, Decision]:
        listed = [
            {"id": qid, "question": q.instructions, "answers": q.options()} for qid, q in questions.items()
        ]
        fields: dict[str, Any] = {qid: (Literal[tuple(q.options())], ...) for qid, q in questions.items()}
        schema = create_model("DecideAnswers", **fields)
        answer = await self.complete_json(
            load_prompt("decide_fallback"),
            schema,
            values={"questions": json.dumps(listed, ensure_ascii=False, indent=1)},
            untrusted={"state": state},
        )
        model = self.settings.aol_text_model
        decided: dict[str, Decision] = {}
        for qid, question in questions.items():
            value = str(getattr(answer, qid))
            number = float(value) if isinstance(question, Score) else 1.0
            decided[qid] = Decision(value, number, None, model)
        return decided

    # ---- transport ----

    async def _post(self, path: str, body: dict[str, Any], model: str) -> dict[str, Any]:
        """Send one request once this machine's model lock is free; the timeout counts from the send."""
        try:
            async with self.lock.hold() as waited_s:
                _WAITED.set(_WAITED.get() + waited_s)
                if waited_s >= WAIT_NOTE_S:
                    self.tracer.check("model lock", f"waited {waited_s:.0f} s for another model call")
                return await self._send(path, body, model)
        except ModelBusy as exc:
            raise ModelUnavailable(str(exc)) from None

    async def _send(self, path: str, body: dict[str, Any], model: str) -> dict[str, Any]:
        url = self.settings.ollama_url.rstrip("/") + path
        try:
            response = await self.http.post(url, json=body)
        except httpx.ConnectError:
            raise ModelUnavailable(
                f"Ollama is not running at {self.settings.ollama_url} — start it with: open -a Ollama"
            ) from None
        except httpx.TimeoutException:
            raise ModelUnavailable(
                f"{model} took longer than {self.settings.aol_model_timeout_s:.0f} s (AOL_MODEL_TIMEOUT_S)"
            ) from None
        if response.status_code == 404:
            raise ModelUnavailable(f"model {model} is not downloaded — run: ollama pull {model}")
        if response.status_code >= 400:
            raise ModelUnavailable(f"Ollama answered {response.status_code}: {response.text[:300]}")
        data: dict[str, Any] = response.json()
        return data

    def _record(self, call: ModelCall, started: float) -> None:
        call.ms = int((time.perf_counter() - started) * 1000)
        waited = _WAITED.get()
        if waited >= 0.001:
            call.detail["wait_ms"] = int(waited * 1000)  # part of `ms` spent waiting, not working
        _WAITED.set(0.0)
        self.calls.append(call)
        self.tracer.model_call(
            call.name, call.model, call.status, call.tokens_in, call.tokens_out, call.ms, call.detail
        )
