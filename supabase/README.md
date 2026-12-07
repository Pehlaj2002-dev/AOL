# Database

Supabase Postgres + pgvector. The schema changes only through migrations in `supabase/migrations/`.

```bash
supabase init            # once, creates supabase/config.toml (commit it)
supabase link --project-ref <ref>
supabase migration new <name>   # creates a timestamped file; write SQL there
supabase db push          # apply to the linked project
```

Rules:
- Never edit an applied migration; add a new one.
- Normalised (3NF): one fact in one place; many-to-many via join tables; statuses as enums; core fields as
  columns; JSONB only for snapshots (plan brief) and raw payloads (`agent_steps.input/output`).
- Totals are views (`job_usage`), never stored copies.
- Every foreign key has an index. `ON DELETE CASCADE` from `jobs` downward.
- RLS is on for every table; V1 uses the service role key from the CLI only.
- Embedding dimension (1536) must match the embedding model; changing it needs a migration.
