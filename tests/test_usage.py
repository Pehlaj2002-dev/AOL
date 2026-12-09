"""Usage limits (ADR 0008): per-depth limits from config, search allowance, daily search limit."""

from typing import Any

import pytest

from aol.config import Settings
from aol.harness.budget import Budget, depth_caps
from aol.harness.registry import connect_registry
from aol.harness.usage import Kind, UsageToday, over_limit
from aol.mcp_server.contracts import ToolStatus, stops_job
from tests.test_registry import A, FakeTools

SETTINGS = Settings(_env_file=None, aol_daily_searches=60)  # type: ignore[call-arg]


class FakeUsage:
    """In-memory usage log."""

    def __init__(self, searches: int = 0) -> None:
        self.used = UsageToday(searches)
        self.records: list[tuple[str, str, int]] = []
        self.broken_read = False
        self.broken_write = False

    async def today(self) -> UsageToday:
        if self.broken_read:
            raise ConnectionError("db down")
        return self.used

    async def record(self, kind: Kind, name: str, searches: int = 0) -> None:
        if self.broken_write:
            raise ConnectionError("db down")
        self.records.append((kind, name, searches))


# ---- per-depth limits come from config ----


def test_depth_caps_come_from_config() -> None:
    custom = Settings(_env_file=None, aol_quick_searches=3)  # type: ignore[call-arg]
    assert depth_caps("quick", custom) == {"rounds": 4, "pages": 12, "searches": 3}
    budget = Budget.for_depth("quick", share=0.5, settings=custom)
    assert (budget.searches, budget.pages) == (2, 6)


def test_default_daily_searches_fit_tavilys_free_plan() -> None:
    defaults = Settings(_env_file=None)  # type: ignore[call-arg]
    assert defaults.aol_daily_searches * 14 <= 1000  # Tavily's free credits a month


def test_no_dollar_settings_left() -> None:
    fields = Settings.model_fields
    assert not [name for name in fields if "usd" in name or "budget_period" in name]


# ---- over_limit ----


@pytest.mark.parametrize(
    ("used", "searches", "expected"),
    [
        (UsageToday(5), 1, None),
        (UsageToday(59), 1, None),
        (UsageToday(60), 1, "daily search limit reached"),
        (UsageToday(60), 0, None),  # a call that makes no search is never stopped
    ],
)
def test_over_limit(used: UsageToday, searches: int, expected: str | None) -> None:
    reason = over_limit(used, SETTINGS, searches=searches)
    if expected is None:
        assert reason is None
    else:
        assert reason is not None
        assert expected in reason


# ---- the registry applies them ----


def budget(**kwargs: Any) -> Budget:
    return Budget(rounds=8, pages=30, **kwargs)


async def test_search_allowance_per_job() -> None:
    tools = FakeTools()
    async with connect_registry(budget(searches=2), server=tools.server) as reg:
        results = [await reg.call("search", {"query": f"q{n}"}) for n in range(3)]
    assert [r.status for r in results] == [ToolStatus.OK, ToolStatus.OK, ToolStatus.REFUSED]
    assert "search allowance used up" in str(results[2].error)
    assert tools.names_sent() == ["search", "search"]


async def test_daily_search_limit_refuses_search_but_not_fetch() -> None:
    tools = FakeTools()
    async with connect_registry(budget(), server=tools.server, usage=FakeUsage(searches=60)) as reg:
        reg.settings = SETTINGS
        reg.allow_urls([A])
        searched = await reg.call("search", {"query": "Apex"})
        fetched = await reg.call("fetch", {"urls": [A]})
    assert searched.status is ToolStatus.REFUSED
    assert "daily search limit reached" in str(searched.error)
    assert stops_job(searched)  # no later search in the job can work: research stops (graph.py)
    assert fetched.status is ToolStatus.OK  # our own downloads are not limited per day
    assert tools.names_sent() == ["fetch"]


async def test_searches_are_counted_and_fetches_are_not() -> None:
    tools = FakeTools()
    usage = FakeUsage()
    async with connect_registry(budget(), server=tools.server, usage=usage) as reg:
        reg.settings = SETTINGS
        await reg.call("search", {"query": "Apex"})
        await reg.call("fetch", {"urls": [A]})
    assert usage.records == [("search", "search", 1)]


async def test_unreadable_usage_log_stops_searches() -> None:
    tools = FakeTools()
    usage = FakeUsage()
    usage.broken_read = True
    async with connect_registry(budget(), server=tools.server, usage=usage) as reg:
        result = await reg.call("search", {"query": "Apex"})
    assert result.status is ToolStatus.REFUSED
    assert "usage log unreadable" in str(result.error)
    assert stops_job(result)
    assert tools.sent == []


async def test_failed_usage_write_keeps_the_result_with_a_note() -> None:
    tools = FakeTools()
    usage = FakeUsage()
    usage.broken_write = True
    async with connect_registry(budget(), server=tools.server, usage=usage) as reg:
        result = await reg.call("search", {"query": "Apex"})
    assert result.status is ToolStatus.OK
    assert "search not counted" in result.data["usage_note"]
