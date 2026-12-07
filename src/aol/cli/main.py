"""`aol` command line."""

import typer
from rich.console import Console

from aol.core.state import Depth, JobRequest

app = typer.Typer(help="AOL: agentic deep research with verified citations.", no_args_is_help=True)
console = Console()

_TRUE = {"true", "yes", "1"}
_FALSE = {"false", "no", "0"}


def parse_bool(value: str, option: str) -> bool:
    """Parse true/false (also yes/no, 1/0, any case) for options the spec writes as `--opt true|false`."""
    key = value.strip().lower()
    if key in _TRUE:
        return True
    if key in _FALSE:
        return False
    raise typer.BadParameter(f"{option} must be true or false, got {value!r}")


@app.command()
def run(
    question: str = typer.Argument(..., help="The research request"),
    hitl: str = typer.Option(
        "false", "--hitl", metavar="true|false", help="Confirm the plan before research"
    ),
    depth: str = typer.Option("standard", help="quick | standard | deep"),
    since: str | None = typer.Option(None, help="Start of time range, e.g. 2025-12"),
    region: str | None = typer.Option(None, help="Country to focus on, by name (e.g. Pakistan)"),
) -> None:
    """Start a research job."""
    if depth not in ("quick", "standard", "deep"):
        raise typer.BadParameter("depth must be quick, standard or deep")
    d: Depth = depth  # type: ignore[assignment]
    request = JobRequest(
        question=question,
        human_in_loop=parse_bool(hitl, "--hitl"),
        depth=d,
        time_range=since,
        region=region.strip() if region else None,
    )
    console.print(request.model_dump())
    console.print("[yellow]Graph not implemented yet (see docs/implementation-plan.md).[/yellow]")


@app.command()
def status(job_id: str) -> None:
    """Show a job's status and step log."""
    console.print(f"TODO: status for {job_id}")


@app.command(name="eval")
def eval_(tag: str = typer.Option(..., help="Name for this eval run")) -> None:
    """Run evals/queries.yaml and score it against the previous tag."""
    console.print(f"TODO: eval run {tag}")


if __name__ == "__main__":
    app()
