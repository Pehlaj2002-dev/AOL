# PRD: AOL V1 — Agentic Deep Research Engine

As of 2026-12-07 · Shared version: https://claude.ai/artifact/PkG96J17jyGwE11sDb7yB5

## 1. Overview
AOL V1 is an open deep-research engine, run from the terminal, that turns one question into a cited report
where every factual sentence is backed by a verified quote. It ships as a CLI and an MCP tool server; an API on
AWS SAM follows after V1.

**Problem.** Manual research takes hours per topic. Plain LLM answers invent facts and pad with filler. Fixed
scrapers follow the same steps every time and cannot notice what is missing. Commercial deep-research tools are
costly at volume and cannot be built into our products.

**Solution.** An LLM planner reads the request and decides which research sub-agents to run. Each sub-agent
researches one angle through our own MCP tools and keeps only facts whose exact quote is found on the page. A
writer builds the report from those facts, and every sentence is verified before it is kept.

**Positioning.** A general tool: anyone can use it for any topic.

## 2. Goals and non-goals
**Goals (V1)**
1. One command runs a full research job from a single question.
2. An LLM planner decides the research sub-agents per request; no fixed templates.
3. Human-in-the-loop is optional: `human_in_loop: true | false`.
4. Every factual sentence cites a fact backed by an exact, code-checked quote.
5. All tools run behind our own MCP server, usable by other agents later.
6. A runtime harness enforces budgets, retries, loop limits and step logging.
7. An evaluation harness scores every change against a fixed query set.
8. Research is saved and reused through memory with freshness rules.

**Non-goals (V1):** web UI; API server and AWS SAM deployment; voice; multi-language reports; HRMS integration;
LinkedIn or sites that prohibit scraping; logins; CAPTCHA bypass; learned strategies (procedural memory);
the NLI verification check.

## 3. How it works
![Research flow](research-flow.svg)

1. **Fill slots.** A cheap model extracts subject, goal, scope and output from the request, using context,
   memory and one quick search to resolve ambiguous names.
2. **Plan.** The strong-tier planner (`prompts/planner.md`) decides the sub-agents: objective, key questions,
   done-when test, starting queries, budget share. Judgements become synthesis questions for the writer.
   Limits: quick ≤ 3, standard ≤ 5, deep ≤ 8 sub-agents.
3. **Human-in-the-loop (optional).** If true: pause, show plan + up to 3 questions with defaults, resume on
   confirm/edit (`prompts/planner_revise.md`); with no response the job stays paused. If false: run on defaults, list assumptions in the report.
4. **Plan check.** Every angle serves a required finding, no overlap, within limits.
5. **Research loop.** Sub-agents in parallel; each round think → up to 5 tools → observe. Facts only via
   `extract_facts` with an exact quote. Angles fresh in memory are skipped.
6. **Coverage check.** Each angle: answered / thin / conflicting / empty against its done-when test.
   Gaps get one targeted extra round, never two. "Confirmed not public" counts as done.
7. **Angle notes.** Per angle: takeaway, cited facts, inferences, gaps.
8. **Write.** Strong model, notes only. Sections: verified facts, inferences, recommendations, couldn't verify.
9. **Verify.** Per sentence: citations exist (code), numbers/names match quotes (code), LLM judge for unclear
   cases. Keep / rewrite once and re-verify / remove. > 20% removed → flagged.
10. **Brief check and save.** Judge confirms the report serves the goal; everything is saved for reuse.

## 4. Architecture
![Architecture](architecture.svg)

| Component | Technology |
| --- | --- |
| Orchestration | LangGraph (Python), Postgres checkpointer |
| Tool server | MCP Python SDK; stdio in V1, streamable HTTP later |
| Search | Provider interface: Tavily and Brave (chosen by eval) |
| Fetch | httpx + Trafilatura |
| Browser | Playwright (Chromium), optional, only for `needs_render` pages |
| Models | OpenRouter in three tiers: cheap, agent, strong |
| Storage, memory | PostgreSQL 16+ with pgvector (plain Postgres, no hosted platform; ADR 0005) |

The model adapter calls OpenRouter directly for planner, agents and writer; `extract_facts` calls it through the
MCP server. Per-job limits live in the harness; outside-world rules live in the server.

**Search notes.** Tavily's synthesized `answer` is always off; its snippets choose what to fetch and are never
used as quotes. Tavily Extract may be used as a fallback for sites that block our IPs.

## 5. Interfaces
```
aol run "<question>" --hitl true|false --depth quick|standard|deep [--since 2025-12] [--region Pakistan]
aol status <job_id>
aol eval --tag <name>
```

| Parameter | Type | Default | Effect |
| --- | --- | --- | --- |
| question | string | required | The request as written |
| human_in_loop | bool | false | Pause after planning for confirm or edit |
| depth | quick/standard/deep | standard | Sub-agent limit and budget |
| time_range | string | inferred | Overrides the planner's time scope |
| region | country name (e.g. Pakistan) | inferred | Country the research focuses on; search is restricted to it and every angle is scoped to it |
| context | object | empty | Optional facts about the asker or task |

**MCP tools** — all return `{status, data, cost_usd, latency_ms}`; server guards: robots.txt, SSRF check on
every redirect, 7-day page cache, timeouts.

| Tool | Input | Returns |
| --- | --- | --- |
| search | query, filters | titles, URLs, snippets |
| fetch | urls (≤ 5) | snapshot id, 150-word preview, links, status (15 s timeout) |
| render | url, actions? | as fetch; Playwright; optional (20 s timeout) |
| extract_facts | snapshot id, angle question | facts saved (quote-checked) |
| check_coverage | job id | status per angle |
| memory_lookup | query, max age | prior facts with age |

Fetch statuses: `ok`, `needs_render`, `blocked`, `robots_disallowed`, `unsupported_content`, `error`.

## 6. Requirements
| ID | Requirement |
| --- | --- |
| FR1 | `aol run` accepts a question and parameters and returns a job ID immediately. |
| FR2 | Job status stored: planning, awaiting_confirmation, researching, writing, verifying, done, failed. |
| FR3 | Planner output validated against the schema; errors returned to the planner once. |
| FR4 | With HITL true, the graph interrupts after planning and stays paused (awaiting_confirmation) until the user confirms or edits; no timeout. |
| FR5 | Sub-agents run in parallel, up to 5 tool calls per round, within budget share. |
| FR6 | All tools are called through the MCP server. |
| FR7 | A fact is saved only if its quote is in the stored text after whitespace/Unicode normalisation. |
| FR8 | Coverage check rates each angle; at most one extra targeted round. |
| FR9 | The writer uses angle notes only; every factual sentence cites fact IDs. |
| FR10 | Each sentence passes verification; rewrites re-verified once; outcomes stored. |
| FR11 | > 20% sentences removed, or brief check failed → report flagged. |
| FR12 | Every tool and model call logged in `agent_steps` with tokens, cost, latency. |
| FR13 | A crashed job resumes from its last checkpoint. |
| FR14 | Memory reuses facts within each angle's freshness window. |

**Non-functional:** quick < 2 min, standard < 5 min · one failed page/tool/model call never fails the job ·
per-job budget enforced in code · keys from env / AWS Secrets Manager · SSRF protection · page text untrusted
in every prompt · robots.txt respected, no logins, no CAPTCHA bypass, no personal data about private people ·
full step log per job viewable from the CLI.

## 7. Success metrics
| Metric | V1 target |
| --- | --- |
| Factual sentences with a valid citation | 100% |
| Angle recall vs human ideal angles | ≥ 80% |
| Sentences removed by verification | < 10% average |
| Reports passing the brief check | ≥ 90% |
| Pages read successfully by fetch | ≥ 80% |
| Unique domains per standard report | ≥ 8 |
| Standard job duration | < 5 min |
| Average cost per standard report | under agreed budget (open) |

## 8. Risks
| Risk | Mitigation |
| --- | --- |
| Two weeks is tight | Render and judge tuning cut first; NLI and API already out |
| Vague or overlapping angles | Schema validation, plan check, angle recall in evals |
| Agent loops or stops early | Hard budgets, repeat detection, one gap round |
| Cheap models break JSON | Schema validation, one retry, fallback model |
| Prompt injection from pages | Previews only in agent context; pages treated as data |
| Sites block server IPs | Fetch first, Tavily Extract / render fallback, skip blocked |
| Database size and connections grow with use | Connection pool, store clean text not HTML, cache pruning |
| Quote match fails on formatting | Normalise whitespace and Unicode before matching |
| Weak local (Pakistan) coverage | 5 local queries in evals; compare providers |

## 9. Open decisions
- [ ] Final model per tier (candidates: GLM 5.3 Flash, Gemini 3.5 Flash-Lite, DeepSeek V4.1 Flash, Claude Sonnet 5.5)
- [ ] Search provider: Tavily or Brave (decided by eval)
- [ ] Per-depth budgets: rounds, pages, cost
- [ ] Cost target per standard report
- [ ] Whether `render` is in V1
- [ ] API server + AWS SAM design (after V1)
