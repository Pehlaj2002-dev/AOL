import pytest

from aol.harness.budget import Budget, BudgetExceeded, round_allowances, split_allowance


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


# ---- split between angles ----


def test_split_never_overruns_and_never_starves_the_last_angle() -> None:
    # quick job, Dec 9: 5 searches left, shares 40/40/20; the third angle used to get none
    split = split_allowance(5, {"a": 0.4, "b": 0.4, "c": 0.2})
    assert sum(split.values()) == 5
    assert min(split.values()) >= 1


@pytest.mark.parametrize("total", [0, 1, 2, 7, 23])
def test_split_adds_up_to_the_total_for_any_size(total: int) -> None:
    shares = {"a": 0.5, "b": 0.3, "c": 0.15, "d": 0.05}
    split = split_allowance(total, shares)
    assert sum(split.values()) == total
    if total < len(shares):
        assert split["a"] >= split["d"]  # the scarce ones go to the largest shares


def test_round_one_leaves_the_gap_reserve_and_the_entity_search() -> None:
    job = Budget.for_job("quick")
    shares = {"a": 0.4, "b": 0.4, "c": 0.2}
    first = round_allowances("quick", shares, 1)
    assert sum(a["searches"] for a in first.values()) == job.searches - job.reserved_searches - 1
    assert sum(a["pages"] for a in first.values()) == job.pages - job.reserved_pages
    gap = round_allowances("quick", {"c": 0.2}, 2)
    assert gap["c"] == {"searches": job.reserved_searches, "pages": job.reserved_pages}
