"""Per-job budgets, enforced in code (never by the prompt)."""

from dataclasses import dataclass, field

from aol.core.state import Depth

# TODO(open decision): confirm per-depth numbers after the first eval baseline.
DEFAULTS: dict[str, dict[str, float]] = {
    "quick": {"rounds": 4, "pages": 12, "cost_usd": 0.15},
    "standard": {"rounds": 8, "pages": 30, "cost_usd": 0.50},
    "deep": {"rounds": 14, "pages": 70, "cost_usd": 1.50},
}
MAX_PARALLEL_CALLS = 5


class BudgetExceeded(Exception):
    """Raised by the harness; the graph turns it into a forced `finish`."""


@dataclass
class Budget:
    rounds: int
    pages: int
    cost_usd: float
    used_rounds: int = 0
    used_pages: int = 0
    used_cost_usd: float = 0.0
    seen_urls: set[str] = field(default_factory=set)
    seen_queries: set[str] = field(default_factory=set)

    @classmethod
    def for_depth(cls, depth: Depth, share: float = 1.0) -> "Budget":
        d = DEFAULTS[depth]
        return cls(
            rounds=max(1, round(d["rounds"] * share)),
            pages=max(1, round(d["pages"] * share)),
            cost_usd=d["cost_usd"] * share,
        )

    def remaining(self) -> dict[str, float]:
        return {
            "rounds": self.rounds - self.used_rounds,
            "pages": self.pages - self.used_pages,
            "cost_usd": round(self.cost_usd - self.used_cost_usd, 4),
        }

    def exhausted(self) -> bool:
        r = self.remaining()
        return r["rounds"] <= 0 or r["pages"] <= 0 or r["cost_usd"] <= 0

    def charge(self, *, rounds: int = 0, pages: int = 0, cost_usd: float = 0.0) -> None:
        self.used_rounds += rounds
        self.used_pages += pages
        self.used_cost_usd += cost_usd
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
