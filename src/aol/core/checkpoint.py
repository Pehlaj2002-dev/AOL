"""Where the graph saves its state after every stage, so a crashed or paused job continues (FR4, FR13).

LangGraph's Postgres checkpointer keeps its tables in their own `langgraph` schema and creates or upgrades
them itself with `setup()` (ADR 0009: the one exception to "schema changes only through db/migrations").
The schema itself is made by a migration. Without a database, state lives in memory for this run only.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from psycopg import AsyncConnection
from psycopg.rows import dict_row

CHECKPOINT_SCHEMA = "langgraph"
CONNECT_TIMEOUT_S = 5


@asynccontextmanager
async def open_checkpointer(
    database_url: str, timeout_s: float = CONNECT_TIMEOUT_S
) -> AsyncIterator[tuple[BaseCheckpointSaver[Any], str | None]]:
    """Yields (Postgres checkpointer, None), or (in-memory checkpointer, reason) without a database."""
    if not database_url:
        yield InMemorySaver(), "job state kept in memory only (DATABASE_URL is not set): it cannot be resumed"
        return
    try:
        conn = await AsyncConnection.connect(
            database_url,
            autocommit=True,
            prepare_threshold=0,
            row_factory=dict_row,
            connect_timeout=int(timeout_s),
            options=f"-c search_path={CHECKPOINT_SCHEMA}",
        )
    except Exception:  # refused connection or timeout: no database
        yield InMemorySaver(), "job state kept in memory only (database unavailable): it cannot be resumed"
        return
    try:
        saver = AsyncPostgresSaver(conn)
        await saver.setup()  # creates or upgrades LangGraph's own tables in the langgraph schema
        yield saver, None
    finally:
        await conn.close()
