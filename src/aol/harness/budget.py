"""Per-job budgets, enforced in code (never by the prompt). Values come from config (ADR 0008)."""

from dataclasses import dataclass, field

from aol.config import Settings, get_settings
from aol.core.state import Depth

MAX_PARALLEL_CALLS = 5


class BudgetExceeded(Exception):
    """Raised by the harness; the graph turns it into a forced `finish`."""


def depth_caps(depth: Depth, settings: Settings | None = None) -> dict[str, int]:
    """The per-job caps for a depth, from config: rounds, pages, searches."""
    s = settings or get_settings()
    return {
        "rounds": getattr(s, f"aol_{depth}_rounds"),
        "pages": getattr(s, f"aol_{depth}_pages"),
        "searches": getattr(s, f"aol_{depth}_searches"),
    }


@dataclass
class Budget:
    rounds: int
    pages: int
    searches: int = 1_000
    used_rounds: int = 0
    used_pages: int = 0
    used_searches: int = 0
    reserved_pages: int = 0  # held back for the gap round: not spendable until `release_reserve`
    reserved_searches: int = 0
    seen_urls: set[str] = field(default_factory=set)
    seen_queries: set[str] = field(default_factory=set)

    @classmethod
    def for_depth(cls, depth: Depth, share: float = 1.0, settings: Settings | None = None) -> "Budget":
        """A job's budget (share=1) or a sub-agent's slice of it (e.g. share=0.25)."""
        caps = depth_caps(depth, settings)
        return cls(
            rounds=max(1, round(caps["rounds"] * share)),
            pages=max(1, round(caps["pages"] * share)),
            searches=max(1, round(caps["searches"] * share)),
        )

    @classmethod
    def for_job(cls, depth: Depth, settings: Settings | None = None) -> "Budget":
        """A job's budget, with AOL_GAP_RESERVE of its pages and searches held back for the gap round, so
        round 1 cannot leave the gap round with nothing to search or read."""
        s = settings or get_settings()
        budget = cls.for_depth(depth, settings=s)
        budget.hold_reserve(s.aol_gap_reserve)
        return budget

    def hold_reserve(self, share: float) -> None:
        """Hold back `share` of the pages and searches (at least one of each when share > 0)."""
        if share <= 0:
            return
        self.reserved_pages = min(self.pages - 1, max(1, round(self.pages * share)))
        self.reserved_searches = min(self.searches - 1, max(1, round(self.searches * share)))

    def release_reserve(self) -> bool:
        """Make the held-back pages and searches spendable. Returns True if there was a reserve."""
        held = self.reserved_pages + self.reserved_searches > 0
        self.reserved_pages = self.reserved_searches = 0
        return held

    def remaining(self) -> dict[str, int]:
        """What can be spent now (the reserve is not, until it is released)."""
        return {
            "rounds": self.rounds - self.used_rounds,
            "pages": self.pages - self.reserved_pages - self.used_pages,
            "searches": self.searches - self.reserved_searches - self.used_searches,
        }

    def exhausted(self) -> bool:
        """True when rounds or pages are used up. Searches running out only stops searching."""
        r = self.remaining()
        return r["rounds"] <= 0 or r["pages"] <= 0

    def charge(self, *, rounds: int = 0, pages: int = 0, searches: int = 0) -> None:
        self.used_rounds += rounds
        self.used_pages += pages
        self.used_searches += searches
        if self.exhausted():
            raise BudgetExceeded(str(self.remaining()))

    def new_urls(self, urls: list[str]) -> list[str]:
        """Drop URLs already fetched in this job (URL de-duplication)."""
        fresh = [u for u in urls if u not in self.seen_urls]
        self.seen_urls.update(fresh)
        return fresh

    def is_repeat_query(self, query: str) -> bool:
        key = " ".join(query.lower().split())
        if key in self.seen_queries:
            return True
        self.seen_queries.add(key)
        return False
