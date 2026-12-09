"""`aol run`, `aol resume`, `aol status`: run the research graph and watch each stage as it happens."""

import sys
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import typer
from langchain_core.runnables import RunnableConfig
from langgraph.types import Command, Interrupt
from rich.console import Console
from rich.markdown import Markdown
from rich.table import Table

from aol.config import get_settings
from aol.core.checkpoint import open_checkpointer
from aol.core.graph import Graph, build_graph
from aol.core.jobs import JobStore, open_job_store
from aol.core.nodes import Stages
from aol.core.slots import Tools
from aol.core.state import Depth, JobRequest, Plan, UserQuestion
from aol.harness.budget import Budget
from aol.harness.models import ModelClient
from aol.harness.registry import connect_registry
from aol.harness.tracing import Tracer
from aol.harness.usage import open_usage_log

console = Console()


def _config(job_id: str) -> RunnableConfig:
    return {"configurable": {"thread_id": job_id}}


@asynccontextmanager
async def open_tools(depth: Depth) -> AsyncIterator[Tools]:
    """The job's tool registry: the MCP tools server (a subprocess), the job's budget for its depth, and
    the daily search count when the database is up."""
    url = get_settings().database_url.get_secret_value()
    async with (
        open_usage_log(url) as (usage, _),
        connect_registry(Budget.for_job(depth), usage=usage) as tools,
    ):
        yield tools


NOTHING = {"", "no", "n", "none", "nothing", "-"}


def say(line: str) -> None:
    """Progress from inside a stage (e.g. each research round), printed as it happens."""
    console.print(f"    [dim]·[/dim] {line}", highlight=False)


def describe(node: str, update: dict[str, Any] | None) -> str:
    """A short line for what one stage did."""
    u = update or {}
    if node == "fill_slots" and u.get("slots"):
        slots = u["slots"]
        line = f"subject: {slots['subject']}  ({len(u.get('entity_matches', []))} search matches)"
        if slots.get("candidates"):
            line += f"  [yellow]could be:[/yellow] {', '.join(slots['candidates'])}"
        if slots.get("questions"):
            line += f"  [yellow]{len(slots['questions'])} question(s) for you[/yellow]"
        return line
    if node == "plan" and u.get("plan"):
        return f"{len(u['plan']['subagents'])} angles (plan v{u.get('plan_version', 1)})"
    if node == "plan_check":
        return "failed: " + "; ".join(u["plan_errors"]) if u.get("plan_errors") else "ok"
    if node == "research":
        angle = next(iter(u.get("angles", {}).values()), None)
        return f"{angle['angle_id']} (round {angle['round']}): {angle['summary']}" if angle else ""
    if node == "coverage":
        ratings = ", ".join(f"{a['angle_id']}: {a['coverage']}" for a in u.get("angles", {}).values())
        return ratings + (f"  → gap round for {', '.join(u['gap_round'])}" if u.get("gap_round") else "")
    if node == "angle_notes":
        notes = u.get("notes", {}).values()
        cited = sum(len(n["fact_ids"]) for n in notes)
        return f"{len(notes)} notes, {cited} facts cited" if notes else ""
    if node == "verify":
        return "rewrite once" if u.get("rewrite") else "ok"
    return ""


def show_plan(payload: dict[str, Any]) -> None:
    plan = Plan.model_validate(payload["plan"])
    console.print(f"\n[bold]Plan v{payload.get('plan_version', 1)}[/bold]  goal: {plan.brief.goal}")
    table = Table("angle", "objective", "share")
    for angle in plan.subagents:
        table.add_row(angle.title, angle.objective, f"{angle.budget_share:.0%}")
    console.print(table)
    console.print(f"  subject: {plan.brief.subject}")
    for assumption in plan.assumptions:
        console.print(f"  [yellow]assumed:[/yellow] {assumption}")
    if plan.questions_for_user:
        console.print("  [bold]The planner is not sure about these; it used the defaults:[/bold]")
    for question in plan.questions_for_user:
        console.print(f"  ? {question.question}  (default: {question.default})")


def answer_questions(questions: list[UserQuestion]) -> list[str]:
    """Ask each question: a number picks an option, Enter keeps the default, other text is the answer.
    Returns one line per answer that differs from the default."""
    changed = []
    for question in questions:
        console.print(f"\n[bold]? {question.question}[/bold]  [dim]{question.why}[/dim]")
        for n, option in enumerate(question.options, 1):
            mark = "  [dim](default)[/dim]" if option == question.default else ""
            console.print(f"   {n}. {option}{mark}")
        raw = typer.prompt("  your answer (number or text)", default="", show_default=False).strip()
        if raw.isdigit() and 1 <= int(raw) <= len(question.options):
            answer = question.options[int(raw) - 1]
        else:
            answer = raw or question.default
        if answer != question.default:
            changed.append(f'Answer to "{question.question}": {answer}')
    return changed


def ask_review(pause: Interrupt) -> dict[str, str] | None:
    """Ask the user to confirm or edit the plan. None: leave the job paused."""
    show_plan(pause.value)
    if not sys.stdin.isatty():
        return None
    answers = answer_questions(Plan.model_validate(pause.value["plan"]).questions_for_user)
    if answers:
        console.print("\n[yellow]Your answers change the plan; it will be revised and shown again.[/yellow]")
        more = typer.prompt("Anything else to change? (Enter for no)", default="", show_default=False)
        extra = [] if more.strip().lower() in NOTHING else [more.strip()]
        return {"action": "edit", "edits": "\n".join([*answers, *extra])}
    choice = typer.prompt("confirm / edit / later", default="confirm").strip().lower()
    if choice.startswith("c"):
        return {"action": "confirm"}
    if choice.startswith("e"):
        return {"action": "edit", "edits": typer.prompt("What should change?")}
    return None


FAILED_EXIT_CODE = 1  # `aol run` / `aol resume` exit with this when the job failed, so scripts can tell


async def drive(graph: Graph, job_id: str, first: Any, jobs: JobStore | None, can_resume: bool) -> None:
    """Run the graph until it finishes, pauses for the user, or a stage fails. A failed job ends the command
    with exit code 1 (a pause for review is not a failure: exit code 0)."""
    config = _config(job_id)
    pending: Any = first
    try:
        while True:
            async for update in graph.astream(pending, config, stream_mode="updates"):
                for node, values in update.items():
                    if node != "__interrupt__":
                        console.print(f"  [cyan]▶ {node}[/cyan] ✓  [dim]{describe(node, values)}[/dim]")
            state = await graph.aget_state(config)
            if not state.interrupts:
                break
            answer = ask_review(state.interrupts[0])
            if answer is None:
                console.print(f"[yellow]Paused for your review.[/yellow] Continue with: aol resume {job_id}")
                return
            pending = Command(resume=answer)
    except Exception as exc:  # a stage failed: the job keeps its last saved stage
        message = f"{type(exc).__name__}: {exc}"
        if jobs is not None:
            await jobs.set_status(job_id, "failed", message)
        console.print(f"[red]Job failed:[/red] {message}")
        if can_resume:
            console.print(f"Continue from the last saved stage with: aol resume {job_id}")
        raise typer.Exit(FAILED_EXIT_CODE) from exc
    show_outcome(state.values)
    if state.values.get("status") == "failed":
        raise typer.Exit(FAILED_EXIT_CODE)


def show_outcome(values: dict[str, Any]) -> None:
    status = values.get("status", "?")
    colour = "green" if status == "done" else "red"
    console.print(f"\nstatus: [{colour}]{status}[/{colour}]")
    if values.get("error"):
        console.print(f"[red]{values['error']}[/red]")
    for flag in values.get("flags", []):
        console.print(f"[yellow]flag:[/yellow] {flag}")
    if values.get("open_gaps"):
        console.print(f"[yellow]still open after the gap round:[/yellow] {', '.join(values['open_gaps'])}")
    if values.get("report"):
        as_markdown = values.get("request", {}).get("report_format", "markdown") == "markdown"
        console.print()
        console.print(Markdown(values["report"]) if as_markdown else values["report"])


async def run_job(request: JobRequest, stages: Stages | None = None) -> str:
    """Start a job: save it, print its id at once (FR1), then run the graph."""
    url = get_settings().database_url.get_secret_value()
    async with (
        open_job_store(url) as (jobs, jobs_note),
        open_checkpointer(url) as (saver, saver_note),
        ModelClient(tracer=Tracer(verbose=True)) as models,  # prints one line per model call
        open_tools(request.depth) as tools,
    ):
        stages = stages or Stages(models=models, tools=tools, progress=say)
        for note in (jobs_note, saver_note):
            if note:
                console.print(f"[yellow]Note:[/yellow] {note}")
        job_id = await jobs.create(request) if jobs else str(uuid.uuid4())
        console.print(f"job [bold]{job_id}[/bold]  depth={request.depth}  hitl={request.human_in_loop}")
        graph = build_graph(stages, jobs, saver)
        first = {"job_id": job_id, "request": request.model_dump(mode="json")}
        await drive(graph, job_id, first, jobs, can_resume=saver_note is None)
    return job_id


async def resume_job(job_id: str) -> None:
    """Continue a paused job (asks for the review again) or a failed one (from its last saved stage)."""
    url = get_settings().database_url.get_secret_value()
    async with (
        open_job_store(url) as (jobs, _),
        open_checkpointer(url) as (saver, saver_note),
        ModelClient(tracer=Tracer(verbose=True)) as models,  # prints one line per model call
    ):
        if saver_note:
            console.print(f"[red]Cannot resume:[/red] {saver_note}")
            raise typer.Exit(1)
        row = await jobs.get(job_id) if jobs else None
        depth: Depth = row.depth if row else "standard"  # type: ignore[assignment]
        async with open_tools(depth) as tools:
            stages = Stages(models=models, tools=tools, progress=say)
            await _resume(build_graph(stages, jobs, saver), job_id, jobs)


async def _resume(graph: Graph, job_id: str, jobs: JobStore | None) -> None:
    state = await graph.aget_state(_config(job_id))
    if not state.values:
        console.print(f"[red]No saved state for job {job_id}.[/red]")
        raise typer.Exit(1)
    if not state.next:
        console.print(f"Job {job_id} already finished.")
        show_outcome(state.values)
        return
    console.print(f"job [bold]{job_id}[/bold]  continuing at: {', '.join(state.next)}")
    if state.interrupts:
        answer = ask_review(state.interrupts[0])
        if answer is None:
            console.print("[yellow]Still paused.[/yellow]")
            return
        await drive(graph, job_id, Command(resume=answer), jobs, can_resume=True)
    else:
        await drive(graph, job_id, None, jobs, can_resume=True)


async def show_status(job_id: str) -> None:
    url = get_settings().database_url.get_secret_value()
    async with open_job_store(url) as (jobs, note), open_checkpointer(url) as (saver, _):
        if jobs is None:
            console.print(f"[red]{note}[/red]")
            raise typer.Exit(1)
        row = await jobs.get(job_id)
        if row is None:
            console.print(f"[red]No job {job_id}.[/red]")
            raise typer.Exit(1)
        state = await build_graph(None, None, saver).aget_state(_config(job_id))
    console.print(
        f"job {row.id}\n  question: {row.question}\n  depth: {row.depth}  hitl: {row.human_in_loop}"
    )
    console.print(f"  status: [bold]{row.status}[/bold]  updated: {row.updated_at:%Y-%m-%d %H:%M:%S}")
    if row.error:
        console.print(f"  error: [red]{row.error}[/red]")
    if state.next:
        console.print(f"  next stage: {', '.join(state.next)}  (aol resume {row.id})")
