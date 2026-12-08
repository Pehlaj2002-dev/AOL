# Database

Plain PostgreSQL 16 or later with the pgvector extension (ADR 0005). Any Postgres works as long as pgvector
is installed: Postgres.app, Docker, or a managed server. The app connects with `DATABASE_URL` only.
The schema changes only through migrations in `db/migrations/`.

**Postgres.app (macOS, includes pgvector).** Start the server, then create the role, database and
extensions once (`vector` needs a superuser, so create it here rather than in the migration):
```bash
PSQL=/Applications/Postgres.app/Contents/Versions/latest/bin/psql
$PSQL -d postgres -c "create role aol login password 'aol';" -c "create database aol owner aol;"
$PSQL -d aol -c "create extension if not exists vector;" -c "create extension if not exists pgcrypto;"
```

**Docker.** `docker compose up -d` starts Postgres 16 + pgvector with the same role and database.

```bash
uv run python scripts/migrate.py           # apply pending files, tracked in schema_migrations
uv run python scripts/migrate.py --status  # see applied / pending
```
New migration: add `db/migrations/YYYYMMDDHHMMSS_<name>.sql`. Files are applied in name order, each in one
transaction. Reset local Docker data: `docker compose down -v && docker compose up -d`, then migrate again.

Rules:
- Never edit an applied migration; add a new one.
- Normalised (3NF): one fact in one place; many-to-many via join tables; statuses as enums; core fields as
  columns; JSONB only for snapshots (plan brief) and raw payloads (`agent_steps.input/output`).
- Totals are views (`job_usage`), never stored copies.
- Every foreign key has an index. `ON DELETE CASCADE` from `jobs` downward.
- Access control is by database role: the app's role owns the schema. Add row-level security in a migration
  only when several users or tenants share one database.
- Embedding dimension (1536) must match the embedding model; changing it needs a migration.
