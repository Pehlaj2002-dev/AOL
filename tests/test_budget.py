import pytest

from aol.harness.budget import Budget, BudgetExceeded


def test_share_scales_budget() -> None:
    full = Budget.for_depth("standard")
    half = Budget.for_depth("standard", share=0.5)
    assert half.pages < full.pages


def test_charge_raises_when_exhausted() -> None:
    b = Budget(rounds=1, pages=10)
    with pytest.raises(BudgetExceeded):
        b.charge(rounds=1)


def test_url_dedup_and_repeat_queries() -> None:
    b = Budget.for_depth("quick")
    assert b.new_urls(["https://a.com", "https://b.com"]) == ["https://a.com", "https://b.com"]
    assert b.new_urls(["https://a.com", "https://c.com"]) == ["https://c.com"]
    assert not b.is_repeat_query("Apex Logistics news")
    assert b.is_repeat_query("apex  logistics NEWS")


def test_job_budget_holds_a_reserve_until_released() -> None:
    b = Budget.for_job("quick")  # 12 pages, 8 searches; AOL_GAP_RESERVE 0.2
    assert (b.reserved_pages, b.reserved_searches) == (2, 2)
    assert b.remaining()["pages"] == 10
    assert b.remaining()["searches"] == 6
    b.charge(pages=9)
    with pytest.raises(BudgetExceeded):
        b.charge(pages=1)  # round 1 cannot spend the reserve
    assert b.release_reserve() is True
    assert b.remaining()["pages"] == 2
    assert not b.exhausted()
    assert b.release_reserve() is False


def test_reserve_never_takes_the_whole_budget() -> None:
    b = Budget(rounds=4, pages=1, searches=1)
    b.hold_reserve(0.5)
    assert (b.remaining()["pages"], b.remaining()["searches"]) == (1, 1)
