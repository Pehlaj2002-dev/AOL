"""Usage limits across jobs (ADR 0008): a daily search count, so Tavily's free 1,000 searches a month last.

Per-job limits live in budget.py; this adds up every job and every `aol tool call`. Each search is written
to `usage_log`. Before a search, `over_limit()` says why it must not run, or None if it may.
Model calls run locally (Ollama) and cost nothing, so there are no dollar caps.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import date, datetime, time
from typing import Literal, Protocol

from psycopg_pool import AsyncConnectionPool

from aol.config import Settings

CONNECT_TIMEOUT_S = 5
Kind = Literal["model", "search", "other"]


@dataclass(frozen=True)
class UsageToday:
    searches: int


class UsageLog(Protocol):
    async def today(self) -> UsageToday:
        """What has been used today (local time)."""
        ...

    async def record(self, kind: Kind, name: str, searches: int = 0) -> None:
        """Add one call to the log."""
        ...


def start_of_today() -> datetime:
    """Local midnight, as an aware datetime, so "today" matches the user's clock."""
    return datetime.combine(date.today(), time.min).astimezone()


def over_limit(used: UsageToday, settings: Settings, searches: int) -> str | None:
    """Why a call that makes `searches` searches must not run, or None."""
    if searches and used.searches + searches > settings.aol_daily_searches:
        return (
            f"daily search limit reached: {used.searches} of {settings.aol_daily_searches} today "
            "(AOL_DAILY_SEARCHES); resets at midnight"
        )
    return None


class PostgresUsageLog:
    def __init__(self, pool: AsyncConnectionPool) -> None:
        self._pool = pool

    async def today(self) -> UsageToday:
        async with self._pool.connection() as conn:
            cursor = await conn.execute(
                "select coalesce(sum(searches), 0)::int from usage_log where at >= %s", (start_of_today(),)
            )
            row = await cursor.fetchone()
        return UsageToday(searches=int(row[0]) if row else 0)

    async def record(self, kind: Kind, name: str, searches: int = 0) -> None:
        async with self._pool.connection() as conn:
            await conn.execute(
                "insert into usage_log (kind, name, searches) values (%s, %s, %s)", (kind, name, searches)
            )


@asynccontextmanager
async def open_usage_log(
    database_url: str, timeout_s: float = CONNECT_TIMEOUT_S
) -> AsyncIterator[tuple[UsageLog | None, str | None]]:
    """Yields (log, None), or (None, reason) when the database is missing or down: then only the
    per-job limits apply, and the caller says so."""
    if not database_url:
        yield None, "daily search limit not checked: DATABASE_URL is not set"
        return
    pool = AsyncConnectionPool(database_url, min_size=1, max_size=2, open=False, kwargs={"autocommit": True})
    try:
        await pool.open(wait=True, timeout=timeout_s)
    except Exception:  # PoolTimeout or a refused connection: no database
        await pool.close()
        yield None, "daily search limit not checked: database unavailable"
        return
    try:
        yield PostgresUsageLog(pool), None
    finally:
        await pool.close()
