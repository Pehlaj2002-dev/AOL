# 0008: Usage limits (no dollar caps)

- Status: accepted (values are proposals until the CTO signs off ClickUp S1-06)
- Date: 2026-12-08

## Context
The sprint (Dec 8 to 21, 2026) is a buildout on a near-zero budget. Both models now run locally in Ollama on the
MacBook (Jev for classifications, Qwen for text; see docs/implementation-plan.md), so model calls cost nothing.
An earlier version of this ADR capped dollars per job, per day and in total for a $4 OpenRouter budget; with
local models those caps never trigger, so they were removed. What is still scarce: Tavily's free plan
(1,000 searches a month), the time a job takes, and how much text a small local model can handle per call.

## Decision
- **Per job** (harness/budget.py, values in config): quick 4 rounds / 12 pages / 8 searches,
  standard 8 / 30 / 20, deep 14 / 70 / 40. Rounds or pages running out ends the job; searches running out
  only stops searching.
- **Across jobs** (harness/usage.py): every search through the registry is written to `usage_log`, and the
  registry refuses a search once today's count reaches `AOL_DAILY_SEARCHES` (60; 14 days x 60 stays inside
  Tavily's free 1,000). "Today" is the local day. **Fail closed:** if the log cannot be read, searches are
  refused. Fetches are our own downloads and are not limited per day.
- **Model calls** (day 3): output capped at `AOL_MAX_OUTPUT_TOKENS` (2,000); page text cut to
  `AOL_EXTRACT_MAX_INPUT_TOKENS` (6,000) before extract_facts.
- `ToolResult.cost_usd` stays in the tool contract (AGENTS.md rule 2) and reports 0; nothing adds it up.
- `aol tool budget` shows the per-job limits and today's searches.

## Consequences
- If a paid model or paid search comes back (the optional OpenRouter backup, the hosted API after V1), dollar
  caps need to come back with it: a new ADR.
- Without a database only the per-job limits apply, and the CLI says so.
- `aol tool search` and `aol tool fetch` call the tools directly and are not counted; `aol tool call` and jobs
  go through the registry and are.
