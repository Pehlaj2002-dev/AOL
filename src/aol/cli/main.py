"""`aol` command line."""

import asyncio
import json
from pathlib import Path
from typing import Annotated

import typer
from pydantic import ValidationError
from rich.console import Console

from aol.cli.jobs import export_report, resume_job, run_job, show_status
from aol.cli.options import DepthChoice, FormatChoice
from aol.cli.tools import tool_app
from aol.core.state import JobRequest, ReportFormat

app = typer.Typer(help="AOL: agentic deep research with verified citations.", no_args_is_help=True)
app.add_typer(tool_app, name="tool")
console = Console()

_TRUE = {"true", "yes", "1"}
_FALSE = {"false", "no", "0"}

# JobRequest field -> how the user wrote it on the command line, for error messages.
_OPTION_NAMES = {
    "question": "QUESTION",
    "human_in_loop": "--hitl",
    "depth": "--depth",
    "time_range": "--since",
    "region": "--region",
    "context": "--context",
    "report_format": "--format",
}


def parse_bool(value: str, option: str) -> bool:
    """Parse true/false (also yes/no, 1/0, any case) for options the spec writes as `--opt true|false`."""
    key = value.strip().lower()
    if key in _TRUE:
        return True
    if key in _FALSE:
        return False
    raise typer.BadParameter(f"must be true or false, got {value!r}", param_hint=option)


def parse_context(value: str | None) -> dict[str, object]:
    """Parse --context: a JSON object of facts about the asker or task."""
    if value is None:
        return {}
    try:
        parsed = json.loads(value)
    except json.JSONDecodeError as exc:
        raise typer.BadParameter(f"must be a JSON object ({exc.msg})", param_hint="--context") from None
    if not isinstance(parsed, dict):
        raise typer.BadParameter('must be a JSON object, e.g. \'{"team": "sales"}\'', param_hint="--context")
    return parsed


def validation_message(error: ValidationError) -> str:
    """One line per invalid parameter, named as the user typed it."""
    lines = []
    for item in error.errors():
        field = str(item["loc"][0]) if item["loc"] else ""
        message = item["msg"].removeprefix("Value error, ")
        lines.append(f"{_OPTION_NAMES.get(field, field)}: {message}")
    return "\n".join(lines)


@app.command()
def run(
    question: Annotated[str, typer.Argument(help="The research request, in your own words")],
    hitl: Annotated[
        str,
        typer.Option(
            "--hitl", metavar="true|false", help="Pause after planning so you can confirm or edit the plan"
        ),
    ] = "false",
    depth: Annotated[
        DepthChoice,
        typer.Option(case_sensitive=False, help="How much research: up to 3 / 5 / 8 sub-agents"),
    ] = DepthChoice.standard,
    since: Annotated[
        str | None,
        typer.Option(metavar="YYYY[-MM[-DD]]", help="Only research from this date on, e.g. 2025-12"),
    ] = None,
    region: Annotated[
        str | None, typer.Option(help="Country to focus on, by name or code, e.g. Pakistan or PK")
    ] = None,
    context: Annotated[
        str | None,
        typer.Option(metavar="JSON", help='Facts about you or the task, e.g. \'{"team": "sales"}\''),
    ] = None,
    report_format: Annotated[
        FormatChoice,
        typer.Option("--format", case_sensitive=False, help="Report as markdown or plain text"),
    ] = FormatChoice.markdown,
    out: Annotated[
        Path | None,
        typer.Option("--out", help="Also save the report to this file (e.g. reports/tavily.md)"),
    ] = None,
) -> None:
    """Start a research job."""
    try:
        request = JobRequest.model_validate(
            {
                "question": question,
                "human_in_loop": parse_bool(hitl, "--hitl"),
                "depth": depth.value,
                "time_range": since,
                "region": region,
                "context": parse_context(context),
                "report_format": report_format.value,
            }
        )
    except ValidationError as exc:
        raise typer.BadParameter(validation_message(exc)) from None
    asyncio.run(run_job(request, out=out))


@app.command()
def resume(job_id: Annotated[str, typer.Argument(help="The job id `aol run` printed")]) -> None:
    """Continue a job paused for your review, or a failed one from its last saved stage."""
    asyncio.run(resume_job(job_id))


@app.command()
def status(job_id: Annotated[str, typer.Argument(help="The job id `aol run` printed")]) -> None:
    """Show a job's status and the stage it will continue from."""
    asyncio.run(show_status(job_id))


@app.command()
def report(
    job_id: Annotated[str, typer.Argument(help="The job id `aol run` printed")],
    report_format: Annotated[
        FormatChoice | None,
        typer.Option("--format", case_sensitive=False, help="markdown or text (default: the job's own)"),
    ] = None,
    out: Annotated[Path | None, typer.Option("--out", help="Save to this file instead of printing")] = None,
) -> None:
    """Show or save a finished job's report, in markdown or plain text."""
    wanted: ReportFormat | None = report_format.value if report_format else None
    asyncio.run(export_report(job_id, wanted, out))


@app.command(name="eval")
def eval_(tag: str = typer.Option(..., help="Name for this eval run")) -> None:
    """Run evals/queries.yaml and score it against the previous tag."""
    console.print(f"TODO: eval run {tag}")


if __name__ == "__main__":
    app()
