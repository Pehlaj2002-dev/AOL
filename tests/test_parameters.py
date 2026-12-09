import pytest
from pydantic import ValidationError
from typer.testing import CliRunner

from aol.cli import main as cli_main
from aol.cli.main import app
from aol.core.regions import country_name
from aol.core.state import JobRequest

runner = CliRunner()


def _request(**overrides: object) -> JobRequest:
    return JobRequest.model_validate({"question": "Research Apex Logistics", **overrides})


# ---- JobRequest ----


def test_defaults() -> None:
    r = _request()
    assert (r.human_in_loop, r.depth, r.time_range, r.region) == (False, "standard", None, None)
    assert r.context == {}
    assert r.report_format == "markdown"


@pytest.mark.parametrize(("value", "expected"), [("TEXT", "text"), (" Markdown ", "markdown")])
def test_report_format_is_case_insensitive(value: str, expected: str) -> None:
    assert _request(report_format=value).report_format == expected


def test_bad_report_format() -> None:
    with pytest.raises(ValidationError):
        _request(report_format="pdf")


def test_question_whitespace_is_collapsed() -> None:
    assert _request(question="  Research   Apex\nLogistics ").question == "Research Apex Logistics"


@pytest.mark.parametrize("question", ["", "  ", "hi", "x" * 2001])
def test_bad_question(question: str) -> None:
    with pytest.raises(ValidationError):
        _request(question=question)


@pytest.mark.parametrize(("value", "expected"), [("DEEP", "deep"), (" Quick ", "quick")])
def test_depth_is_case_insensitive(value: str, expected: str) -> None:
    assert _request(depth=value).depth == expected


def test_bad_depth() -> None:
    with pytest.raises(ValidationError):
        _request(depth="huge")


@pytest.mark.parametrize("since", ["2025", "2025-12", "2025-12-01", " 2025-12 "])
def test_good_since(since: str) -> None:
    assert _request(time_range=since).time_range == since.strip()


@pytest.mark.parametrize("since", ["last year", "2025-13", "2025-02-30", "25-12", "2025/12", "", "2999-01"])
def test_bad_since(since: str) -> None:
    with pytest.raises(ValidationError):
        _request(time_range=since)


@pytest.mark.parametrize(
    ("region", "expected"),
    [
        ("Pakistan", "Pakistan"),
        ("pakistan", "Pakistan"),
        ("PK", "Pakistan"),
        ("PAK", "Pakistan"),
        ("UK", "United Kingdom"),
        ("uae", "United Arab Emirates"),
        ("Russia", "Russia"),
        ("South Korea", "South Korea"),
        ("  United   States ", "United States"),
    ],
)
def test_region_is_normalised(region: str, expected: str) -> None:
    assert _request(region=region).region == expected


@pytest.mark.parametrize("region", ["Narnia", "Lahore", "", "  "])
def test_bad_region(region: str) -> None:
    with pytest.raises(ValidationError):
        _request(region=region)


def test_country_name_unknown() -> None:
    assert country_name("Narnia") is None


# ---- CLI ----


captured: list[JobRequest] = []


@pytest.fixture(autouse=True)
def _capture_request(monkeypatch: pytest.MonkeyPatch) -> None:
    """These tests check how the CLI reads its options; they don't run the research graph."""
    captured.clear()

    async def fake_run_job(request: JobRequest, stages: object = None, out: object = None) -> str:
        captured.append(request)
        return "job-1"

    monkeypatch.setattr(cli_main, "run_job", fake_run_job)


def _run(*args: str) -> tuple[int, str]:
    result = runner.invoke(app, ["run", *args], env={"COLUMNS": "200"})
    return result.exit_code, result.output


def test_cli_all_parameters() -> None:
    code, out = _run(
        "Research Apex Logistics",
        "--hitl", "true",
        "--depth", "Deep",
        "--since", "2025-12",
        "--region", "pk",
        "--context", '{"team": "sales"}',
        "--format", "Text",
    )  # fmt: skip
    assert code == 0, out
    [request] = captured
    assert request.report_format == "text"
    assert (request.human_in_loop, request.depth, request.time_range, request.region, request.context) == (
        True,
        "deep",
        "2025-12",
        "Pakistan",
        {"team": "sales"},
    )


@pytest.mark.parametrize(
    ("args", "expected"),
    [(["--hitl", "TRUE"], True), (["--hitl", "no"], False), ([], False)],
)
def test_cli_hitl(args: list[str], expected: bool) -> None:
    code, out = _run("Research Apex", *args)
    assert code == 0, out
    assert captured[0].human_in_loop is expected


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (["hi"], "QUESTION"),
        (["Research Apex", "--hitl", "maybe"], "must be true or false"),
        (["Research Apex", "--depth", "huge"], "huge"),
        (["Research Apex", "--since", "last year"], "--since"),
        (["Research Apex", "--since", "2999-01"], "in the future"),
        (["Research Apex", "--region", "Narnia"], "not a known country"),
        (["Research Apex", "--context", "[1]"], "JSON object"),
        (["Research Apex", "--context", "{bad"], "JSON object"),
        (["Research Apex", "--format", "pdf"], "pdf"),
    ],
)
def test_cli_rejects_bad_values_cleanly(args: list[str], message: str) -> None:
    code, out = _run(*args)
    assert code == 2
    assert message in out
    assert "Traceback" not in out
    assert "errors.pydantic.dev" not in out
