# 0005: Plain PostgreSQL + pgvector instead of Supabase

- Status: accepted
- Date: 2026-12-08
- Supersedes: the storage location in 0002 ("Postgres on Supabase")

## Context
V1 planned to store jobs, facts, the page cache, the run log, memory (pgvector) and the LangGraph checkpointer
in Supabase. AOL uses none of Supabase's extras (auth, REST API, storage, edge functions, dashboards): it talks
to the database only through a Postgres connection string. Depending on a hosted platform adds an account,
plan limits and CLI tooling with no benefit for V1.

## Decision
Use plain PostgreSQL 16 or later with the pgvector extension, reached only through `DATABASE_URL`. Migrations live in
`db/migrations/` and are applied by `scripts/migrate.py`, which records them in `schema_migrations`.
For development use Postgres.app or `docker-compose.yml`; any Postgres with pgvector works (setup in `db/README.md`).

## Consequences
- No vendor account or CLI; the same migrations run anywhere Postgres runs (local, RDS, a VM).
- We own backups, upgrades and connection pooling for any shared deployment.
- No Supabase row-level-security setup: access is controlled by database roles. Add RLS in a migration if
  several users or tenants ever share one database.
