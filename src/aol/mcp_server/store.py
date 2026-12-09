"""Page store: saves what search and fetch read, and serves the 7-day page cache.

Tables (db/migrations): domains (one row per site) -> pages (one row per URL) -> page_snapshots (one row
per read, with the clean text). This is the only code that writes them. Tools take a `PageStore`, so tests
pass an in-memory fake and tools still work, unsaved, when the database is unavailable.
"""

import hashlib
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta
from typing import Literal, Protocol
from urllib.parse import urlsplit

import psycopg
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool
from pydantic import BaseModel, Field

from aol.mcp_server.contracts import ToolStatus

CACHE_DAYS = 7  # a fetched page younger than this is served from the store instead of the web
CONNECT_TIMEOUT_S = 5

Via = Literal["fetch", "render", "provider_extract"]


class StoreError(Exception):
    """The database could not be reached or refused a query. Tools turn this into a note, never a failure."""


class NewSnapshot(BaseModel):
    """One read of a page, as it will be saved. `text` is the clean text (never HTML), unchanged."""

    url: str
    status: ToolStatus
    via: Via = "fetch"
    http_status: int | None = None
    title: str | None = None
    published_at: date | None = None
    text: str | None = None
    final_url: str | None = None
    detail: str | None = None
    injection_flags: list[str] = Field(default_factory=list)


class StoredSnapshot(NewSnapshot):
    """A saved snapshot, as read back from the store."""

    id: str
    fetched_at: datetime


class NewFact(BaseModel):
    """A fact whose quote was found in its snapshot's text. The span is in the normalised text
    (quotes.normalize), the same text `find_quote` searched."""

    snapshot_id: str
    statement: str
    quote: str
    quote_start: int
    quote_end: int
    event_date: str | None = None


class StoredFact(BaseModel):
    """A saved fact with where it came from, as the coverage check and the writer read it."""

    id: str
    statement: str
    quote: str
    event_date: str | None = None
    url: str
    injection_flags: list[str] = Field(default_factory=list)
    source_kind: str | None = None  # the site's kind (domains.kind), None until labelled
    snapshot_id: str | None = None  # the page snapshot the quote is in


class MemoryFact(StoredFact):
    """A saved fact found by meaning (memory_lookup), with when its page was read."""

    fetched_at: datetime
    similarity: float  # cosine similarity to the query, 0..1


class PageStore(Protocol):
    async def save(self, snapshot: NewSnapshot) -> str:
        """Save one snapshot (creating its domain and page rows if new). Returns the snapshot id."""
        ...

    async def cached(self, url: str, max_age: timedelta) -> StoredSnapshot | None:
        """The newest `ok` snapshot of this URL that we fetched ourselves within `max_age`, if any."""
        ...

    async def snapshot(self, snapshot_id: str) -> StoredSnapshot | None:
        """One saved snapshot by id, or None if there is no such snapshot."""
        ...

    async def facts(self, fact_ids: list[str]) -> list[StoredFact]:
        """Saved facts by id, in the order asked; unknown ids are left out."""
        ...

    async def save_embeddings(self, vectors: dict[str, list[float]], model: str) -> None:
        """Save one vector per fact id (replacing an older one)."""
        ...

    async def similar_facts(
        self, vector: list[float], model: str, max_age: timedelta, limit: int, before: datetime | None = None
    ) -> list[MemoryFact]:
        """Facts whose embedding (from `model`) is closest to `vector`, from pages read within `max_age`,
        saved before `before` (the job's start: a job's own facts are not memory)."""
        ...

    async def facts_without_embeddings(self, model: str, limit: int) -> list[tuple[str, str]]:
        """(id, statement) of facts with no vector from `model` yet: for the backfill."""
        ...

    async def domain_kind(self, host: str) -> str | None:
        """The site's kind, or None if it has not been labelled yet."""
        ...

    async def set_domain_kind(self, host: str, kind: str) -> None:
        """Store the site's kind (once per site)."""
        ...

    async def save_facts(self, facts: list[NewFact]) -> list[str]:
        """Save facts; a fact with the same snapshot and quote span as a saved one reuses its id.
        Returns the ids in the same order."""
        ...


def content_hash(text: str | None) -> str | None:
    """Fingerprint of the text, to spot the same text under two URLs."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest() if text else None


def host_of(url: str) -> str:
    return (urlsplit(url).hostname or "").lower().rstrip(".")


_SAVE_SQL = """
with d as (
  insert into domains (host) values (%(host)s)
  on conflict (host) do update set host = excluded.host
  returning id
), p as (
  insert into pages (url, domain_id) select %(url)s, d.id from d
  on conflict (url) do update set url = excluded.url
  returning id
)
insert into page_snapshots
  (page_id, http_status, status, via, content_hash, title, published_at, text,
   final_url, detail, injection_flags)
select p.id, %(http_status)s, %(status)s::fetch_status, %(via)s, %(content_hash)s, %(title)s,
       %(published_at)s, %(text)s, %(final_url)s, %(detail)s, %(injection_flags)s
from p
returning id
"""

_CACHED_SQL = """
select s.id::text as id, s.fetched_at, s.http_status, s.status::text as status, s.via, s.title,
       s.published_at, s.text, s.final_url, s.detail, s.injection_flags, pg.url
from page_snapshots s
join pages pg on pg.id = s.page_id
where pg.url = %(url)s
  and s.status = 'ok'
  and s.via = 'fetch'
  and s.fetched_at > now() - %(max_age)s
order by s.fetched_at desc
limit 1
"""


_SNAPSHOT_SQL = """
select s.id::text as id, s.fetched_at, s.http_status, s.status::text as status, s.via, s.title,
       s.published_at, s.text, s.final_url, s.detail, s.injection_flags, pg.url
from page_snapshots s
join pages pg on pg.id = s.page_id
where s.id = %(id)s
"""

_SAVE_FACT_SQL = """
with found as (
  select id from facts
  where snapshot_id = %(snapshot_id)s and quote_start = %(quote_start)s and quote_end = %(quote_end)s
  limit 1
), added as (
  insert into facts (snapshot_id, statement, quote, quote_start, quote_end, event_date)
  select %(snapshot_id)s, %(statement)s, %(quote)s, %(quote_start)s, %(quote_end)s, %(event_date)s
  where not exists (select 1 from found)
  returning id
)
select id from found union all select id from added
"""


_FACTS_SQL = """
select f.id::text as id, f.statement, f.quote, f.event_date, coalesce(s.final_url, pg.url) as url,
       s.injection_flags, d.kind as source_kind, s.id::text as snapshot_id
from facts f
join page_snapshots s on s.id = f.snapshot_id
join pages pg on pg.id = s.page_id
join domains d on d.id = pg.domain_id
where f.id = any(%(ids)s::uuid[])
"""


_SAVE_EMBEDDING_SQL = """
insert into fact_embeddings (fact_id, model, embedding) values (%s, %s, %s::vector)
on conflict (fact_id) do update set model = excluded.model, embedding = excluded.embedding
"""

_SIMILAR_SQL = """
select f.id::text as id, f.statement, f.quote, f.event_date, coalesce(s.final_url, pg.url) as url,
       s.injection_flags, s.fetched_at, 1 - (e.embedding <=> %(v)s::vector) as similarity
from fact_embeddings e
join facts f on f.id = e.fact_id
join page_snapshots s on s.id = f.snapshot_id
join pages pg on pg.id = s.page_id
where e.model = %(model)s and s.fetched_at > now() - %(max_age)s
  and (%(before)s::timestamptz is null or f.created_at < %(before)s::timestamptz)
order by e.embedding <=> %(v)s::vector
limit %(limit)s
"""

_WITHOUT_EMBEDDINGS_SQL = """
select f.id::text, f.statement from facts f
left join fact_embeddings e on e.fact_id = f.id
where e.fact_id is null or e.model <> %s
order by f.created_at
limit %s
"""


def vector_literal(vector: list[float]) -> str:
    """pgvector's text form: `[0.1,0.2,…]`."""
    return "[" + ",".join(f"{x:.7g}" for x in vector) + "]"


def is_uuid(value: str) -> bool:
    try:
        uuid.UUID(value)
    except ValueError:
        return False
    return True


class PostgresPageStore:
    """PageStore on PostgreSQL (DATABASE_URL), through a small connection pool."""

    def __init__(self, pool: AsyncConnectionPool) -> None:
        self._pool = pool

    async def save(self, snapshot: NewSnapshot) -> str:
        params = {
            "host": host_of(snapshot.url),
            "url": snapshot.url,
            "http_status": snapshot.http_status,
            "status": snapshot.status.value,
            "via": snapshot.via,
            "content_hash": content_hash(snapshot.text),
            "title": snapshot.title,
            "published_at": snapshot.published_at,
            "text": snapshot.text,
            "final_url": snapshot.final_url,
            "detail": snapshot.detail,
            "injection_flags": snapshot.injection_flags,
        }
        try:
            async with self._pool.connection() as conn:
                row = await (await conn.execute(_SAVE_SQL, params)).fetchone()
        except psycopg.Error as exc:
            raise StoreError(f"could not save {snapshot.url}: {type(exc).__name__}") from exc
        if row is None:
            raise StoreError(f"could not save {snapshot.url}: no id returned")
        return str(row[0])

    async def cached(self, url: str, max_age: timedelta) -> StoredSnapshot | None:
        try:
            async with self._pool.connection() as conn:
                cur = conn.cursor(row_factory=dict_row)
                await cur.execute(_CACHED_SQL, {"url": url, "max_age": max_age})
                row = await cur.fetchone()
        except psycopg.Error as exc:
            raise StoreError(f"could not read the cache for {url}: {type(exc).__name__}") from exc
        return StoredSnapshot.model_validate(row) if row else None

    async def snapshot(self, snapshot_id: str) -> StoredSnapshot | None:
        if not is_uuid(snapshot_id):
            return None
        try:
            async with self._pool.connection() as conn:
                cur = conn.cursor(row_factory=dict_row)
                await cur.execute(_SNAPSHOT_SQL, {"id": snapshot_id})
                row = await cur.fetchone()
        except psycopg.Error as exc:
            raise StoreError(f"could not read snapshot {snapshot_id}: {type(exc).__name__}") from exc
        return StoredSnapshot.model_validate(row) if row else None

    async def facts(self, fact_ids: list[str]) -> list[StoredFact]:
        ids = [i for i in fact_ids if is_uuid(i)]
        if not ids:
            return []
        try:
            async with self._pool.connection() as conn:
                cur = conn.cursor(row_factory=dict_row)
                await cur.execute(_FACTS_SQL, {"ids": ids})
                rows = await cur.fetchall()
        except psycopg.Error as exc:
            raise StoreError(f"could not read facts: {type(exc).__name__}") from exc
        by_id = {row["id"]: StoredFact.model_validate(row) for row in rows}
        return [by_id[i] for i in ids if i in by_id]

    async def domain_kind(self, host: str) -> str | None:
        try:
            async with self._pool.connection() as conn:
                row = await (
                    await conn.execute("select kind from domains where host = %s", (host,))
                ).fetchone()
        except psycopg.Error as exc:
            raise StoreError(f"could not read the kind of {host}: {type(exc).__name__}") from exc
        return str(row[0]) if row and row[0] else None

    async def set_domain_kind(self, host: str, kind: str) -> None:
        try:
            async with self._pool.connection() as conn:
                await conn.execute("update domains set kind = %s where host = %s", (kind, host))
        except psycopg.Error as exc:
            raise StoreError(f"could not save the kind of {host}: {type(exc).__name__}") from exc

    async def save_embeddings(self, vectors: dict[str, list[float]], model: str) -> None:
        rows = [(fact_id, model, vector_literal(v)) for fact_id, v in vectors.items() if is_uuid(fact_id)]
        if not rows:
            return
        try:
            async with self._pool.connection() as conn, conn.cursor() as cur:
                await cur.executemany(_SAVE_EMBEDDING_SQL, rows)
        except psycopg.Error as exc:
            raise StoreError(f"could not save embeddings: {type(exc).__name__}") from exc

    async def similar_facts(
        self, vector: list[float], model: str, max_age: timedelta, limit: int, before: datetime | None = None
    ) -> list[MemoryFact]:
        params = {
            "v": vector_literal(vector),
            "model": model,
            "max_age": max_age,
            "limit": limit,
            "before": before,
        }
        try:
            async with self._pool.connection() as conn:
                cur = conn.cursor(row_factory=dict_row)
                await cur.execute(_SIMILAR_SQL, params)
                rows = await cur.fetchall()
        except psycopg.Error as exc:
            raise StoreError(f"could not search memory: {type(exc).__name__}") from exc
        return [MemoryFact.model_validate(row) for row in rows]

    async def facts_without_embeddings(self, model: str, limit: int) -> list[tuple[str, str]]:
        try:
            async with self._pool.connection() as conn:
                rows = await (await conn.execute(_WITHOUT_EMBEDDINGS_SQL, (model, limit))).fetchall()
        except psycopg.Error as exc:
            raise StoreError(f"could not list facts to embed: {type(exc).__name__}") from exc
        return [(str(fact_id), str(statement)) for fact_id, statement in rows]

    async def save_facts(self, facts: list[NewFact]) -> list[str]:
        ids: list[str] = []
        try:
            async with self._pool.connection() as conn, conn.transaction():
                for fact in facts:
                    row = await (await conn.execute(_SAVE_FACT_SQL, fact.model_dump())).fetchone()
                    if row is None:
                        raise StoreError("could not save a fact: no id returned")
                    ids.append(str(row[0]))
        except psycopg.Error as exc:
            raise StoreError(f"could not save facts: {type(exc).__name__}") from exc
        return ids


@asynccontextmanager
async def open_page_store(
    database_url: str, timeout_s: float = CONNECT_TIMEOUT_S
) -> AsyncIterator[tuple[PageStore | None, str | None]]:
    """Open the page store for the length of a `with` block.

    Yields (store, None), or (None, reason) when there is no DATABASE_URL or Postgres cannot be reached:
    the tools then work as before and say the pages were not saved.
    """
    if not database_url:
        yield None, "not saved: DATABASE_URL is not set"
        return
    pool = AsyncConnectionPool(database_url, min_size=1, max_size=5, open=False, kwargs={"autocommit": True})
    try:
        await pool.open(wait=True, timeout=timeout_s)
    except Exception:  # psycopg_pool raises PoolTimeout; any failure here means "no database"
        await pool.close()
        yield None, "not saved: database unavailable (is Postgres running?)"
        return
    try:
        yield PostgresPageStore(pool), None
    finally:
        await pool.close()
