# AOL V1 progress

Live checklist, shown in the "AOL progress" panel beside the chat. Edit it by hand or let Claude update it.
`- [x]` done · `- [~]` in progress · `- [ ]` to do. The plan behind it: `docs/implementation-plan.md`.

## Tue Dec 8: setup
- [x] Repo setup with uv (no Makefile)
- [x] Plain Postgres + pgvector, migrations applied (ADR 0005)
- [x] MCP server skeleton (MCPServer, mcp 2.x)
- [x] `aol run` parameter checks (hitl, depth, since, region)

## Wed Dec 9: search and fetch
- [x] Live tool trace (`--verbose`) and `aol tool search`
- [x] Region added to the search query, with a note
- [x] Safe fetch: do-not-fetch list, SSRF check, robots.txt, redirects, statuses
- [x] Full page text from Tavily (ADR 0006)
- [x] People-data sites on the do-not-fetch list
- [x] Prompt-injection guard, code layer (ADR 0007)
- [x] Open PR for `feat/research-tools`
- [x] Piece 4: save pages to Postgres, 7-day page cache
- [x] Harness tool registry + MCP client (MCP server tools also save pages)
- [x] Remove do-not-fetch results from search (S1-07)
- [x] Usage limits: per job (rounds, pages, searches), searches per day, token caps; no dollar caps (ADR 0008)
- [x] LangGraph skeleton: all 11 stages as placeholders, parallel research, gap round once, rewrite once, Postgres checkpointer (ADR 0009), `aol run` / `resume` / `status`

## Thu Dec 10: facts, models, planner
- [x] `extract_facts` with exact-quote check (+ injection fence, ADR 0007)
- [x] Model adapter: Jev + Qwen, both local in Ollama; JSON schema check, retry, fallback (harness/models.py)
- [x] Install Ollama + one 7–8B model on the MacBook (Ollama 0.40.21, qwen3:8b)
- [x] Local Jev: autotrust-jev:9b-nvfp4 in Ollama, tested Noul / Choice / Score
- [x] fill_slots: entity search, Qwen slots, Jev subject check; asks the user instead of assuming
- [x] Planner prompt + plan schema check (Qwen; code repairs shares, every finding needs an angle, plan checked before HITL review)
  - Dec 9 check: valid plans for q01–q12 (q13–q15 not run); angle coverage ~61% by hand on held-out q09–q12 (target 80%), accepted for now

## Fri Dec 11: memory, coverage, budget
- [x] `memory_lookup` and `check_coverage` (planner does not see memory yet: needs the eval set first)
- [~] Budget guard and trace logger (trace logger done: agent_steps + aol status)
- [x] 15 eval queries (5 local Pakistani) with ideal angles (`evals/queries.yaml`, shape checked by `aol.evals.queries`)

## Mon Dec 14: HITL and sub-agents
- [x] HITL pause/resume in the CLI, revise prompt (also used for plan-check retries)
- [x] Context builder
- [x] Sub-agent loop: parallel tool calls, loop guard, fetch only known URLs (ADR 0007)

## Tue Dec 15: first report (gate)
- [x] Coverage check + one gap round, angle notes
- [x] First end-to-end report (writer from angle notes, cited; sentence checks come Dec 16)

## Wed Dec 16: writer and checks
- [~] Writer prompt (facts / inferences / recommendations) (v4: source kinds, conflicts, real inferences, decision-only recommendations; code drops repeats and weak-only lead sentences; tune after evals)
- [~] Citation and number/name checks in code (citations, numbers, judge with support + added-reading + relevance questions; names not yet)
- [~] Eval runner and scorers (angle recall/precision scorer done but generous: 85% vs ~61% by hand; runner not built)

## Thu Dec 17: judge
- [ ] LLM judge, rewrite-once loop, removal flag
- [ ] Brief check, save + memory write

## Fri Dec 18: evaluation
- [ ] Eval baseline per search provider, model benchmark per tier
- [ ] Fix top failures; `render` only if fetch success < 80%

## Mon Dec 21: release
- [ ] Resume-from-checkpoint test, error handling
- [ ] README and CLI help
- [ ] Tag `v1.0.0`
