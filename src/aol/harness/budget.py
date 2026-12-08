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

    def remaining(self) -> dict[str, int]:
        return {
            "rounds": self.rounds - self.used_rounds,
            "pages": self.pages - self.used_pages,
            "searches": self.searches - self.used_searches,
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
