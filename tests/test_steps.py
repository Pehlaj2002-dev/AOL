"""The trace logger: trace events become agent_steps rows, saved after each stage, never failing a job."""

from aol.harness.steps import StepRecorder, StepRow, step_row
from aol.harness.tracing import TraceEvent, Tracer
from aol.mcp_server.contracts import ToolResult, ToolStatus


class FakeSteps:
    def __init__(self, broken: bool = False) -> None:
        self.broken = broken
        self.saved: list[tuple[str, list[StepRow]]] = []

    async def add_steps(self, job_id: str, rows: list[StepRow]) -> None:
        if self.broken:
            raise OSError("connection lost")
        self.saved.append((job_id, rows))


def test_a_model_call_keeps_prompt_version_tokens_and_time() -> None:
    event = TraceEvent("model", "planner@v2", "ok", 57_200, {"model": "qwen3:8b", "tokens_in": 2620,
                                                               "tokens_out": 1138})  # fmt: skip
    row = step_row(event)
    assert row == StepRow(step="model", name="planner", prompt_version="v2", model="qwen3:8b", status="ok",
                          latency_ms=57_200, tokens_in=2620, tokens_out=1138)  # fmt: skip


def test_a_tool_call_keeps_its_arguments_and_summary() -> None:
    tracer = Tracer()
    started = tracer.tool_start("search", {"query": "tavily pricing"})
    tracer.tool_end("search", started, {"query": "tavily pricing"},
                    ToolResult(status=ToolStatus.OK, data={"hits": [1, 2]}))  # fmt: skip
    row = step_row(tracer.events[0])
    assert row is not None
    assert (row.step, row.name, row.status) == ("tool", "search", "ok")
    assert row.input == {"query": "tavily pricing"}
    assert row.output == {"summary": "2 hits", "error": None}


def test_checks_are_saved_and_http_events_are_not() -> None:
    check = step_row(TraceEvent("check", "model lock", "refused", 0, {"why": "waited 18 s"}))
    assert check == StepRow(step="check", name="model lock", status="refused", output={"why": "waited 18 s"})
    assert step_row(TraceEvent("http", "GET https://x", "200", 5)) is None


async def test_each_flush_saves_only_new_rows_from_every_tracer_in_order() -> None:
    models, tools = Tracer(), Tracer()
    recorder = StepRecorder([models, tools])
    store = FakeSteps()
    models.model_call("planner@v2", "qwen3:8b", "ok", 10, 5, 100, {})
    recorder.node("plan")
    await recorder.flush(store, "job-1")
    tools.check("budget", "no searches left")
    await recorder.flush(store, "job-1")
    await recorder.flush(store, "job-1")  # nothing new: nothing sent
    assert [[(r.step, r.name) for r in rows] for _, rows in store.saved] == [
        [("model", "planner"), ("node", "plan")],
        [("check", "budget")],
    ]
    assert {job for job, _ in store.saved} == {"job-1"}


async def test_a_database_error_warns_once_and_never_raises() -> None:
    tracer = Tracer()
    warnings: list[str] = []
    recorder = StepRecorder([tracer], warn=warnings.append)
    store = FakeSteps(broken=True)
    for stage in ("plan", "research"):
        recorder.node(stage)
        await recorder.flush(store, "job-1")
    assert warnings == ["trace not saved to agent_steps from here on: OSError: connection lost"]


async def test_without_a_database_rows_are_dropped_quietly() -> None:
    tracer = Tracer()
    recorder = StepRecorder([tracer])
    recorder.node("plan")
    await recorder.flush(None, "job-1")
    assert recorder.pending() == []


def test_status_offers_resume_outright_only_for_paused_or_failed_jobs() -> None:
    from aol.cli.jobs import resume_hint

    assert (
        resume_hint("failed", ["research"], "j1") == "  next stage: research  (continue with: aol resume j1)"
    )
    assert "continue with: aol resume j1" in resume_hint("awaiting_confirmation", ["review"], "j1")
    running = resume_hint("researching", ["research", "research"], "j1")
    assert running == "  running: research  (if its process has stopped, continue with: aol resume j1)"
