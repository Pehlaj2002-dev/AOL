"""PostgresPageStore against a real database. Skipped unless AOL_TEST_DATABASE_URL is set, e.g.
AOL_TEST_DATABASE_URL=postgresql://localhost/aol uv run pytest tests/test_store_postgres.py
Rows it creates are deleted at the end."""

import os
import uuid
from datetime import date, timedelta

import psycopg
import pytest

from aol.mcp_server.contracts import ToolStatus
from aol.mcp_server.store import NewSnapshot, open_page_store

DB = os.environ.get("AOL_TEST_DATABASE_URL", "")
pytestmark = pytest.mark.skipif(not DB, reason="AOL_TEST_DATABASE_URL not set")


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
