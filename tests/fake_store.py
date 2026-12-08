"""In-memory PageStore for offline tests."""

import uuid
from datetime import UTC, datetime, timedelta

from aol.mcp_server.contracts import ToolStatus
from aol.mcp_server.store import NewFact, NewSnapshot, StoredFact, StoredSnapshot, StoreError


class FakeStore:
    def __init__(self, *, broken: bool = False) -> None:
        self.snapshots: list[StoredSnapshot] = []
        self.saved_facts: dict[str, NewFact] = {}
        self.cache_lookups: list[str] = []
        self.broken = broken

    async def save(self, snapshot: NewSnapshot) -> str:
        if self.broken:
            raise StoreError(f"could not save {snapshot.url}: OperationalError")
        stored = StoredSnapshot(**snapshot.model_dump(), id=str(uuid.uuid4()), fetched_at=datetime.now(UTC))
        self.snapshots.append(stored)
        return stored.id

    async def cached(self, url: str, max_age: timedelta) -> StoredSnapshot | None:
        self.cache_lookups.append(url)
        if self.broken:
            raise StoreError(f"could not read the cache for {url}: OperationalError")
        fresh = [
            s
            for s in self.snapshots
            if s.url == url
            and s.status is ToolStatus.OK
            and s.via == "fetch"
            and s.fetched_at > datetime.now(UTC) - max_age
        ]
        return max(fresh, key=lambda s: s.fetched_at) if fresh else None

    async def snapshot(self, snapshot_id: str) -> StoredSnapshot | None:
        if self.broken:
            raise StoreError(f"could not read snapshot {snapshot_id}: OperationalError")
        return next((s for s in self.snapshots if s.id == snapshot_id), None)

    async def save_facts(self, facts: list[NewFact]) -> list[str]:
        if self.broken:
            raise StoreError("could not save facts: OperationalError")
        ids = []
        for fact in facts:
            same = (fact.snapshot_id, fact.quote_start, fact.quote_end)
            found = next(
                (
                    i
                    for i, f in self.saved_facts.items()
                    if (f.snapshot_id, f.quote_start, f.quote_end) == same
                ),
                None,
            )
            if found is None:
                found = str(uuid.uuid4())
                self.saved_facts[found] = fact
            ids.append(found)
        return ids

    async def facts(self, fact_ids: list[str]) -> list[StoredFact]:
        if self.broken:
            raise StoreError("could not read facts: OperationalError")
        out = []
        for fact_id in fact_ids:
            fact = self.saved_facts.get(fact_id)
            if fact is None:
                continue
            snapshot = next(s for s in self.snapshots if s.id == fact.snapshot_id)
            out.append(
                StoredFact(
                    id=fact_id,
                    statement=fact.statement,
                    quote=fact.quote,
                    event_date=fact.event_date,
                    url=snapshot.final_url or snapshot.url,
                    injection_flags=snapshot.injection_flags,
                )
            )
        return out
