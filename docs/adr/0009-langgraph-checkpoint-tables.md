# 0009: LangGraph owns its checkpoint tables, in their own schema

- Status: accepted
- Date: 2026-12-08

## Context
The graph saves its state after every stage with LangGraph's Postgres checkpointer, so a crashed job resumes
(FR13) and a HITL pause can wait without a timeout (FR4). The checkpointer creates its own tables with
`setup()` and upgrades them itself when the library changes (it keeps its own `checkpoint_migrations` table).
AGENTS.md rule 6 says the schema changes only through `db/migrations/`.

## Decision
- The checkpoint tables live in their own schema, `langgraph`, apart from AOL's tables in `public`.
- A migration creates the schema (`20261209030000_langgraph_schema.sql`); `AsyncPostgresSaver.setup()` creates
  and upgrades the tables inside it. The connection sets `search_path=langgraph`, so they land there.
- This is the only exception to rule 6. Our code never writes those tables directly; LangGraph does.
- The job id is the LangGraph thread id, so `aol resume <job_id>` finds a job's saved state.

## Consequences
- LangGraph upgrades are safe: its own migrations run on the next `setup()`.
- Copying LangGraph's SQL into our migrations was rejected: it would quietly break on a library upgrade.
- Dropping the `langgraph` schema forgets every saved job state (reports and facts are in `public` and stay).
