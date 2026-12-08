"""Job rows in the `jobs` table: created when a job starts, status updated at each stage (FR1, FR2)."""

import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from aol.core.job import JobStatus
from aol.core.state import JobRequest

CONNECT_TIMEOUT_S = 5


@dataclass(frozen=True)
class JobRow:
    id: str
    question: str
    depth: str
    human_in_loop: bool
    status: str
    error: str | None
    created_at: datetime
    updated_at: datetime


class JobStore(Protocol):
    async def create(self, request: JobRequest) -> str:
        """Save a new job and return its id."""
        ...

    async def set_status(self, job_id: str, status: JobStatus, error: str | None = None) -> None: ...

    async def get(self, job_id: str) -> JobRow | None: ...


class PostgresJobStore:
    def __init__(self, pool: AsyncConnectionPool) -> None:
        self._pool = pool

    async def create(self, request: JobRequest) -> str:
        # The region and time range ride in `context` until the jobs table gets their own columns.
        context = {
            **request.context,
            "region": request.region,
            "time_range": request.time_range,
            "report_format": request.report_format,
        }
        async with self._pool.connection() as conn:
            cursor = await conn.execute(
                "insert into jobs (question, depth, human_in_loop, context) "
                "values (%s, %s, %s, %s) returning id",
                (request.question, request.depth, request.human_in_loop, Jsonb(context)),
            )
            row = await cursor.fetchone()
        assert row is not None
        return str(row[0])

    async def set_status(self, job_id: str, status: JobStatus, error: str | None = None) -> None:
        async with self._pool.connection() as conn:
            await conn.execute(
                "update jobs set status = %s, error = %s, updated_at = now() where id = %s",
                (status, error, job_id),
            )

    async def get(self, job_id: str) -> JobRow | None:
        try:
            uuid.UUID(job_id)
        except ValueError:
            return None
        async with self._pool.connection() as conn:
            cursor = await conn.execute(
                "select id, question, depth, human_in_loop, status, error, created_at, updated_at "
                "from jobs where id = %s",
                (job_id,),
            )
            row = await cursor.fetchone()
        if row is None:
            return None
        return JobRow(str(row[0]), row[1], str(row[2]), row[3], str(row[4]), row[5], row[6], row[7])


@asynccontextmanager
async def open_job_store(
    database_url: str, timeout_s: float = CONNECT_TIMEOUT_S
) -> AsyncIterator[tuple[JobStore | None, str | None]]:
    """Yields (store, None), or (None, reason) when the database is missing or down."""
    if not database_url:
        yield None, "jobs are not saved: DATABASE_URL is not set"
        return
    pool = AsyncConnectionPool(database_url, min_size=1, max_size=2, open=False, kwargs={"autocommit": True})
    try:
        await pool.open(wait=True, timeout=timeout_s)
    except Exception:  # PoolTimeout or a refused connection: no database
        await pool.close()
        yield None, "jobs are not saved: database unavailable"
        return
    try:
        yield PostgresJobStore(pool), None
    finally:
        await pool.close()
