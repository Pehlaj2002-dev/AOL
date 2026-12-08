# AOL V1 — 2-week implementation plan

10 working days, Tue Dec 8 to Mon Dec 21, 2026. Gate: first end-to-end report on Dec 15; if it slips past
Dec 16, `render` and LLM-judge tuning move after V1.

## Week 1: tools, harness, planner
- [ ] **Tue Dec 8.** Repo setup (`make setup`), Postgres 16+ with pgvector, apply `db/migrations/`. MCP server skeleton over stdio.
- [ ] **Wed Dec 9.** `search` (provider interface: Tavily + Brave) and `fetch` (httpx + Trafilatura) with robots.txt,
      SSRF check, page cache, fetch statuses. Harness tool registry + MCP client.
- [ ] **Thu Dec 10.** `extract_facts` with normalised exact-quote check. Model adapter: OpenRouter tiers, JSON schema
      validation, one retry, fallback. Planner prompt + plan schema validation.
- [ ] **Fri Dec 11.** `memory_lookup`, `check_coverage`. Budget guard, trace logger. Write the 15 eval queries
      (5 local Pakistani) with ideal angles.
- [ ] **Mon Dec 14.** HITL interrupt/resume in CLI, revise prompt; job stays paused until the user responds. Context builder. Sub-agent loop
      with parallel tool calls and loop guard.

**Week 1 exit:** every MCP tool callable from the CLI and logged; planner returns a valid plan for all 15 queries.

## Week 2: loop, verification, evaluation
- [ ] **Tue Dec 15.** Coverage check + one gap round. Angle notes. **First end-to-end report.**
- [ ] **Wed Dec 16.** Writer prompt (facts / inferences / recommendations). Citation + number/name checks in code.
      Eval runner and scorers.
- [ ] **Thu Dec 17.** LLM judge, rewrite-once loop, removal flag. Brief check. Save + memory write.
- [ ] **Fri Dec 18.** Eval baseline with each search provider. Model benchmark per tier. Fix top failures.
      Add `render` only if fetch success < 80%.
- [ ] **Mon Dec 21.** Resume-from-checkpoint test, error handling, README, CLI help. Tag `v1.0.0`.

**Week 2 exit:** eval set meets the targets in `docs/PRD.md` §7; a standard job finishes in < 5 minutes.
