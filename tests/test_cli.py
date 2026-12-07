import pytest
from typer.testing import CliRunner

from aol.cli.main import app

runner = CliRunner()


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        (["--hitl", "true"], True),
        (["--hitl", "TRUE"], True),
        (["--hitl", "yes"], True),
        (["--hitl", "false"], False),
        (["--hitl", "0"], False),
        ([], False),
    ],
)
def test_hitl_takes_true_or_false(args: list[str], expected: bool) -> None:
    result = runner.invoke(app, ["run", "Research Apex Logistics", *args])
    assert result.exit_code == 0, result.output
    assert f"'human_in_loop': {expected}" in result.output


def test_hitl_rejects_other_values() -> None:
    result = runner.invoke(app, ["run", "Research Apex Logistics", "--hitl", "maybe"])
    assert result.exit_code != 0
