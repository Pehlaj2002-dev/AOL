"""Save the job's trace to `agent_steps` (FR12): every model call, tool call, harness check and stage.

The tracers (harness/tracing.py) already collect each event in memory. `StepRecorder` turns the new ones
into rows and hands them to the step store after every stage, and once more when the job ends or fails,
so a crash loses at most the stage that was running. Saving never fails a job: a database error is
reported once and the job goes on.

What a row holds:
    model  name = prompt name, prompt_version = "v2", model, tokens, status, latency
    tool   name = tool, input = the call's arguments, output = one-line summary and error, status, latency
    check  name = the check ("budget", "model lock", …), output = why, status "refused"
    node   name = the stage that just finished, status "ok"

HTTP-level events (`aol tool --verbose`) are not saved: the tool row already covers them.
Model calls made inside the MCP server (extract_facts, check_coverage) are saved as their tool row.
"""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal, Protocol, runtime_checkable

from aol.harness.tracing import TraceEvent, Tracer

StepKind = Literal["model", "tool", "check", "node"]
SAVED_KINDS = frozenset({"model", "tool", "check", "node"})


@dataclass(frozen=True)
class StepRow:
    step: StepKind
    name: str
    status: str
    latency_ms: int | None = None
    prompt_version: str | None = None
    model: str | None = None
    input: dict[str, Any] | None = None
    output: dict[str, Any] | None = None
    tokens_in: int = 0
    tokens_out: int = 0


@runtime_checkable
class StepStore(Protocol):
    async def add_steps(self, job_id: str, rows: list[StepRow]) -> None: ...


def step_row(event: TraceEvent) -> StepRow | None:
    """The `agent_steps` row for one trace event, or None for events that are not saved."""
    if event.kind not in SAVED_KINDS:
        return None
    d = event.detail
    if event.kind == "model":
        name, _, version = event.name.partition("@")
        extra = {k: v for k, v in d.items() if k not in {"model", "tokens_in", "tokens_out"}}
        return StepRow(
            step="model",
            name=name,
            prompt_version=version or None,
            model=d.get("model"),
            status=event.status,
            latency_ms=event.ms,
            tokens_in=int(d.get("tokens_in", 0)),
            tokens_out=int(d.get("tokens_out", 0)),
            output=extra or None,
        )
    if event.kind == "tool":
        return StepRow(
            step="tool",
            name=event.name,
            status=event.status,
            latency_ms=event.ms,
            input=d.get("inputs"),
            output={"summary": d.get("summary"), "error": d.get("error")},
        )
    if event.kind == "check":
        return StepRow(step="check", name=event.name, status=event.status, output={"why": d.get("why")})
    return StepRow(step="node", name=event.name, status=event.status)


class StepRecorder:
    """Reads the tracers' new events and saves them. `warn` is told once if saving fails."""

    def __init__(self, tracers: list[Tracer], warn: Callable[[str], None] | None = None) -> None:
        self.tracers = tracers
        self.warn = warn
        self._saved = [0] * len(tracers)
        self._failed = False

    def node(self, name: str) -> None:
        """A stage finished (recorded on the first tracer, in order with the calls it made)."""
        self.tracers[0].events.append(TraceEvent(kind="node", name=name, status="ok", ms=0))

    def pending(self) -> list[StepRow]:
        """The rows not yet saved; marks them as taken."""
        rows: list[StepRow] = []
        for i, tracer in enumerate(self.tracers):
            new = tracer.events[self._saved[i] :]
            self._saved[i] = len(tracer.events)
            rows += [row for event in new if (row := step_row(event)) is not None]
        return rows

    async def flush(self, store: object, job_id: str) -> None:
        """Save what is new. Without a step store (no database) the rows are dropped."""
        rows = self.pending()
        if not rows or not isinstance(store, StepStore) or self._failed:
            return
        try:
            await store.add_steps(job_id, rows)
        except Exception as exc:  # the trace is a record, never a reason to stop the job
            self._failed = True
            if self.warn is not None:
                self.warn(f"trace not saved to agent_steps from here on: {type(exc).__name__}: {exc}")
