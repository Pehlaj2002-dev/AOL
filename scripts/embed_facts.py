"""Add saved facts to memory: embed every fact that has no vector from AOL_EMBED_MODEL yet.

    uv run python scripts/embed_facts.py

New facts are embedded when extract_facts saves them; this catches facts saved before memory existed, or
while the embedding model was down. Safe to run again: it only picks facts still missing a vector.
"""

import asyncio
import sys

from aol.config import get_settings
from aol.harness.models import ModelClient
from aol.mcp_server.store import open_page_store
from aol.mcp_server.tools.memory import embed_facts

BATCH = 32


async def main() -> int:
    settings = get_settings()
    async with open_page_store(settings.database_url.get_secret_value()) as (store, note):
        if store is None:
            print(note, file=sys.stderr)
            return 1
        done = 0
        async with ModelClient() as models:
            while batch := await store.facts_without_embeddings(settings.aol_embed_model, BATCH):
                error = await embed_facts(store, models, dict(batch))
                if error:
                    print(error, file=sys.stderr)
                    return 1
                done += len(batch)
                print(f"embedded {done} facts")
        print(f"done: {done} facts added to memory ({settings.aol_embed_model})")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
