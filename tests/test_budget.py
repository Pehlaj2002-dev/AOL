import pytest

from aol.harness.budget import Budget, BudgetExceeded


def test_share_scales_budget() -> None:
    full = Budget.for_depth("standard")
    half = Budget.for_depth("standard", share=0.5)
    assert half.pages < full.pages


def test_charge_raises_when_exhausted() -> None:
    b = Budget(rounds=1, pages=10, cost_usd=1.0)
    with pytest.raises(BudgetExceeded):
        b.charge(rounds=1)


def test_url_dedup_and_repeat_queries() -> None:
    b = Budget.for_depth("quick")
    assert b.new_urls(["https://a.com", "https://b.com"]) == ["https://a.com", "https://b.com"]
    assert b.new_urls(["https://a.com", "https://c.com"]) == ["https://c.com"]
    assert not b.is_repeat_query("Apex Logistics news")
    assert b.is_repeat_query("apex  logistics NEWS")
