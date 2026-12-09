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
from aol.harness.steps import StepRow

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


@dataclass(frozen=True)
class StepSummary:
    """A job's trace in totals (`aol status`)."""

    steps: int
    model_calls: int
    tokens_in: int
    tokens_out: int
    model_ms: int
    tool_calls: int
    checks: int
    failed: int  # real errors: a model down, timed out or answering badly; a tool error or bad input
    refused: int  # tool calls a harness rule stopped before sending (budget, repeat): not failures
    slowest: list[tuple[str, str, int]]  # (step, name, latency_ms), slowest first
    model_wait_ms: int = 0  # part of model_ms spent waiting for the model lock (another call was running)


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

    async def add_steps(self, job_id: str, rows: list[StepRow]) -> None:
        """Save trace rows to agent_steps (harness/steps.py)."""
        params = [
            (job_id, r.step, r.name, r.prompt_version, r.model, _json(r.input), _json(r.output), r.status,
             r.tokens_in, r.tokens_out, r.latency_ms)
            for r in rows
        ]  # fmt: skip
        async with self._pool.connection() as conn, conn.cursor() as cursor:
            await cursor.executemany(_INSERT_STEP, params)

    async def step_summary(self, job_id: str, slowest: int = 3) -> StepSummary:
        async with self._pool.connection() as conn:
            totals = await (await conn.execute(_STEP_TOTALS, (job_id,))).fetchone()
            slow = await (await conn.execute(_SLOWEST, (job_id, slowest))).fetchall()
        assert totals is not None  # an aggregate always returns one row
        counts = [int(v) for v in totals]
        steps, model_calls, tokens_in, tokens_out, model_ms, tool_calls, checks, failed, refused, wait_ms = (
            counts
        )
        return StepSummary(
            steps=steps,
            model_calls=model_calls,
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            model_ms=model_ms,
            tool_calls=tool_calls,
            checks=checks,
            failed=failed,
            refused=refused,
            model_wait_ms=wait_ms,
            slowest=[(str(step), str(name), int(ms)) for step, name, ms in slow],
        )


_INSERT_STEP = (
    "insert into agent_steps (job_id, step, name, prompt_version, model, input, output, status, "
    "tokens_in, tokens_out, latency_ms) values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
)
_STEP_TOTALS = """
select count(*),
       count(*) filter (where step = 'model'),
       coalesce(sum(tokens_in), 0),
       coalesce(sum(tokens_out), 0),
       coalesce(sum(latency_ms) filter (where step = 'model'), 0),
       count(*) filter (where step = 'tool'),
       count(*) filter (where step = 'check'),
       count(*) filter (where status in ('error', 'invalid_input', 'unavailable', 'invalid')),
       count(*) filter (where step = 'tool' and status = 'refused'),
       coalesce(sum((output->>'wait_ms')::bigint) filter (where step = 'model'), 0)
from agent_steps where job_id = %s
"""
_SLOWEST = (
    "select step, name, latency_ms from agent_steps where job_id = %s and latency_ms is not null "
    "order by latency_ms desc limit %s"
)


def _json(value: dict[str, object] | None) -> Jsonb | None:
    return Jsonb(value) if value is not None else None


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
