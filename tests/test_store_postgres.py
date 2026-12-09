"""PostgresPageStore against your real Postgres: the DATABASE_URL in .env (the same one `aol` uses).

Runs with the normal `uv run pytest` when that Postgres is up; skipped, with the reason, when it is not.
AOL_TEST_DATABASE_URL, if set, points it at another database instead.
Rows it creates use a random `aol-test-….example` host and are deleted at the end.
"""

import os
import uuid
from datetime import date, timedelta

import psycopg
import pytest

from aol.config import Settings
from aol.mcp_server.contracts import ToolStatus
from aol.mcp_server.store import NewFact, NewSnapshot, open_page_store

# Read at import time: the autouse fixture in conftest.py empties DATABASE_URL for every other test.
DB = os.environ.get("AOL_TEST_DATABASE_URL") or Settings().database_url.get_secret_value()


def _why_skip() -> str | None:
    if not DB:
        return "DATABASE_URL is not set in .env"
    try:
        with psycopg.connect(DB, connect_timeout=2):
            return None
    except psycopg.OperationalError:
        return "Postgres is not reachable at DATABASE_URL (is Postgres.app running?)"


_SKIP = _why_skip()
pytestmark = pytest.mark.skipif(_SKIP is not None, reason=_SKIP or "")


async def test_save_and_read_back_from_postgres() -> None:
    host = f"aol-test-{uuid.uuid4().hex[:8]}.example"
    url = f"https://{host}/page"
    try:
        async with open_page_store(DB) as (store, note):
            assert store is not None, note
            ok = NewSnapshot(
                url=url,
                status=ToolStatus.OK,
                http_status=200,
                title="T",
                published_at=date(2026, 12, 1),
                text="Some clean text.",
                final_url=url + "/final",
                detail="3 words of clean text",
                injection_flags=["role change"],
            )
            first = await store.save(ok)
            await store.save(ok.model_copy(update={"via": "provider_extract"}))
            await store.save(ok.model_copy(update={"status": ToolStatus.BLOCKED, "text": None}))
            cached = await store.cached(url, timedelta(days=7))
            assert cached is not None
            assert cached.id == first  # newest ok *fetch* snapshot, not provider text or a failure
            assert (cached.text, cached.final_url, cached.injection_flags) == (
                "Some clean text.",
                url + "/final",
                ["role change"],
            )
            assert cached.published_at == date(2026, 12, 1)
            assert await store.cached(url, timedelta(seconds=0)) is None
            assert await store.cached(url + "/other", timedelta(days=7)) is None
    finally:
        with psycopg.connect(DB, autocommit=True) as conn:
            conn.execute("delete from pages where url like %s", (f"https://{host}/%",))
            conn.execute("delete from domains where host = %s", (host,))


async def test_usage_log_counts_todays_searches() -> None:
    from aol.harness.usage import open_usage_log

    name = f"aol-test-{uuid.uuid4().hex[:8]}"
    try:
        async with open_usage_log(DB) as (log, note):
            assert log is not None, note
            before = await log.today()
            await log.record("search", name, searches=1)
            await log.record("model", name)
            after = await log.today()
        assert after.searches - before.searches == 1
    finally:
        with psycopg.connect(DB, autocommit=True) as conn:
            conn.execute("delete from usage_log where name = %s", (name,))


async def test_snapshot_by_id_and_facts_saved_once() -> None:
    host = f"aol-test-{uuid.uuid4().hex[:8]}.example"
    url = f"https://{host}/page"
    try:
        async with open_page_store(DB) as (store, note):
            assert store is not None, note
            sid = await store.save(
                NewSnapshot(url=url, status=ToolStatus.OK, text="Apex employs 120 people.")
            )
            snapshot = await store.snapshot(sid)
            assert snapshot is not None
            assert (snapshot.url, snapshot.text) == (url, "Apex employs 120 people.")
            assert await store.snapshot("not-a-uuid") is None
            assert await store.snapshot(str(uuid.uuid4())) is None
            fact = NewFact(
                snapshot_id=sid,
                statement="120 staff",
                quote="employs 120 people",
                quote_start=5,
                quote_end=23,
            )
            first = await store.save_facts([fact, fact.model_copy(update={"quote_start": 0})])
            again = await store.save_facts([fact.model_copy(update={"statement": "reworded"})])
            assert len(set(first)) == 2
            assert again == first[:1]  # same snapshot and span: the saved fact is reused
            read = await store.facts([first[1], "not-a-uuid", str(uuid.uuid4()), first[0]])
            assert [f.id for f in read] == [first[1], first[0]]  # the order asked; unknown ids left out
            assert (read[1].statement, read[1].url) == ("120 staff", url)
            assert read[1].source_kind is None  # not labelled yet
            assert await store.domain_kind(host) is None
            await store.set_domain_kind(host, "news")
            assert await store.domain_kind(host) == "news"
            assert (await store.facts([first[0]]))[0].source_kind == "news"
    finally:
        with psycopg.connect(DB, autocommit=True) as conn:
            conn.execute("delete from pages where url like %s", (f"https://{host}/%",))
            conn.execute("delete from domains where host = %s", (host,))


async def test_trace_steps_are_saved_and_summed() -> None:
    from aol.core.jobs import PostgresJobStore, open_job_store
    from aol.core.state import JobRequest
    from aol.harness.steps import StepRow

    async with open_job_store(DB) as (jobs, note):
        assert isinstance(jobs, PostgresJobStore), note
        job_id = await jobs.create(JobRequest(question="aol-test trace steps"))
        try:
            await jobs.add_steps(
                job_id,
                [
                    StepRow(step="model", name="planner", prompt_version="v2", model="qwen3:8b", status="ok",
                            latency_ms=57_000, tokens_in=2600, tokens_out=1100),
                    StepRow(step="tool", name="search", status="ok", latency_ms=900, input={"query": "q"},
                            output={"summary": "5 hits", "error": None}),
                    StepRow(step="tool", name="fetch", status="error", latency_ms=60_000),
                    StepRow(step="check", name="model lock", status="refused", output={"why": "waited"}),
                    StepRow(step="tool", name="search", status="refused", latency_ms=0),
                    StepRow(step="tool", name="fetch", status="blocked", latency_ms=300),
                    StepRow(step="node", name="plan", status="ok"),
                ],
            )  # fmt: skip
            s = await jobs.step_summary(job_id)
            assert (s.steps, s.model_calls, s.tool_calls, s.checks) == (7, 1, 4, 1)
            assert (s.failed, s.refused) == (1, 1)  # a blocked page is an outcome, not a failure
            assert (s.tokens_in, s.tokens_out, s.model_ms) == (2600, 1100, 57_000)
            assert s.slowest == [
                ("tool", "fetch", 60_000),
                ("model", "planner", 57_000),
                ("tool", "search", 900),
            ]
        finally:
            with psycopg.connect(DB) as conn:
                conn.execute("delete from jobs where id = %s", (job_id,))  # agent_steps cascade


async def test_memory_finds_close_facts_by_vector_within_the_window() -> None:
    from datetime import timedelta

    from aol.harness.models import EMBED_DIMS

    host = f"aol-test-{uuid.uuid4().hex[:8]}.example"
    model = f"test-model-{uuid.uuid4().hex[:6]}"  # only vectors from this model are compared
    near = [1.0] + [0.0] * (EMBED_DIMS - 1)
    far = [0.0, 1.0] + [0.0] * (EMBED_DIMS - 2)
    try:
        async with open_page_store(DB) as (store, note):
            assert store is not None, note
            sid = await store.save(
                NewSnapshot(url=f"https://{host}/p", status=ToolStatus.OK, text="Apex a. Apex b.")
            )
            ids = await store.save_facts(
                [NewFact(snapshot_id=sid, statement="near", quote="Apex a.", quote_start=0, quote_end=7),
                 NewFact(snapshot_id=sid, statement="far", quote="Apex b.", quote_start=8, quote_end=15)]
            )  # fmt: skip
            await store.save_embeddings({ids[0]: near, ids[1]: far}, model)
            found = await store.similar_facts(near, model, timedelta(days=1), 5)
            assert [f.statement for f in found] == ["near", "far"]
            assert found[0].similarity == pytest.approx(1.0)
            assert found[1].similarity == pytest.approx(0.0)
            assert found[0].url == f"https://{host}/p"
            assert await store.similar_facts(near, "another-model", timedelta(days=1), 5) == []
            missing = dict(await store.facts_without_embeddings(model, 10_000))
            assert ids[0] not in missing
    finally:
        with psycopg.connect(DB) as conn:
            conn.execute(
                "delete from pages where domain_id in (select id from domains where host = %s)", (host,)
            )
