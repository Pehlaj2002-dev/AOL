# Database

Postgres 16 + pgvector. V1 runs it locally in Docker; the schema stays compatible with Supabase so the
same migrations can be pushed to a hosted project later. The schema changes only through migrations in
`supabase/migrations/`.

```bash
docker compose up -d                       # start local Postgres (pgvector/pgvector:pg16)
make migrate                               # apply pending files, tracked in schema_migrations
uv run python scripts/migrate.py --status  # see applied / pending
```
New migration: add `supabase/migrations/YYYYMMDDHHMMSS_<name>.sql`. Reset local data:
`docker compose down -v && docker compose up -d && make migrate`.

Rules:
- Never edit an applied migration; add a new one.
- Normalised (3NF): one fact in one place; many-to-many via join tables; statuses as enums; core fields as
  columns; JSONB only for snapshots (plan brief) and raw payloads (`agent_steps.input/output`).
- Totals are views (`job_usage`), never stored copies.
- Every foreign key has an index. `ON DELETE CASCADE` from `jobs` downward.
- RLS is enabled on every table but has no effect for the table owner (the local `aol` user); it matters
  once the DB is shared or hosted.
- Embedding dimension (1536) must match the embedding model; changing it needs a migration.
