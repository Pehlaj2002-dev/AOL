# AOL — Agentic Deep Research Engine

Ask a question, get a cited report. AOL plans its own research sub-agents, searches and reads the web
through its own MCP tool server, keeps only facts backed by exact quotes, and verifies every sentence
before it reaches the report.

> Status: V1 in development (Dec 2026). Terminal only. See `docs/implementation-plan.md`.

## Quick start
```bash
# 1. Install uv: https://docs.astral.sh/uv/
make setup
cp .env.example .env          # fill in the API keys; DATABASE_URL already points at local Postgres
docker compose up -d           # local Postgres 16 + pgvector
make migrate                   # apply supabase/migrations
uv run aol run "Research Apex Logistics in Lahore for a sales pitch" --hitl true --depth standard
```

## How it works
1. Fill slots → 2. LLM planner decides sub-agents → 3. optional human confirmation (`--hitl`)
→ 4. plan check → 5. parallel research loop → 6. coverage check (+1 gap round) → 7. angle notes
→ 8. write → 9. verify every sentence → 10. brief check and save.

![Architecture](docs/architecture.svg)

## Docs
- `AGENTS.md` — rules for contributors and coding agents
- `docs/PRD.md` — product requirements
- `docs/implementation-plan.md` — 2-week plan
- `docs/adr/` — architecture decisions
- `prompts/` — all prompts, versioned
