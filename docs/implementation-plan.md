# AOL V1 — 2-week implementation plan

10 working days, Tue Dec 8 to Mon Dec 21, 2026. Gate: first end-to-end report on Dec 15; if it slips past
Dec 16, `render` and LLM-judge tuning move after V1.

## Week 1: tools, harness, planner
- [ ] **Tue Dec 8.** Repo setup (`uv sync`), Postgres 16+ with pgvector, apply `db/migrations/`. MCP server skeleton over stdio.
- [ ] **Wed Dec 9.** `search` (provider interface: Tavily + Brave) and `fetch` (httpx + Trafilatura) with robots.txt,
      SSRF check, page cache, fetch statuses. Harness tool registry + MCP client.
- [ ] **Thu Dec 10.** `extract_facts` with normalised exact-quote check. Model adapter: Jev + Ollama (see below), JSON schema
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

## Models for this sprint
Both models run locally, so model calls cost nothing; limits are on rounds, pages, searches and tokens
(ADR 0008). The goal is a working buildout.
Two local runners, both in **Ollama** on the MacBook: **Jev** for classifications, **Qwen** for text.
No paid model on the main path. OpenRouter (`typesafe/jev-1.14`) is an optional backup only.

| Runner | Calls | Why | Cost |
|---|---|---|---|
| **Jev**, local: `autotrust-jev:9b-nvfp4` (8 GB, open Apache-2.0 copy of TypeSafe Jev 1.13 by AutoTrust), via Ollama `POST /v1/systemone` | Coverage check (Choice: answered / thin / conflicting / empty) · Judge (Noul: yes/no probability) · Brief check (Score: 6 levels, 0–5) | Typed answers with probabilities and confidence; no text. | free |
| **Qwen**, local: `qwen3:8b` (5.2 GB) via Ollama `POST /api/chat` with `format` = JSON schema, `think: false` | Planner · Sub-agent rounds + angle notes · Extract facts (one per page) · Writer · Fill slots · Revise plan | Every call that writes text. | free |
| Local embedding model (Python) | Memory lookup and save | | free |
| No model | Plan check, HITL pause/resume, search, fetch, citation and number/name checks, saving | | free |

Expected spend: $0. Tests use a fake model; live runs use `quick`.

How we keep an 8B local model usable:
- Structured output: Ollama's `format` (JSON schema) for planner, extract and tool choices, checked with Pydantic,
  1 retry with the error shown to the model.
- Sub-agents choose from a small JSON action (`search` / `fetch` / `done`) instead of free-form tool calling.
- Extract facts: a fact whose quote is not found in the page is dropped (the quote check already does this);
  page text is cut to fit the local context window.
- Small inputs everywhere: previews, not full pages; one page per extract call.

Fallbacks: Ollama not running → the job stops with a clear message (no paid fallback). Low Jev confidence →
the same question goes to Qwen as JSON with the same choices.
Memory: both models together (~14 GB) do not fit in 16 GB at once; Ollama swaps them (a few seconds per swap).
Jev API shape (checked 2026-12-08): Choice options under `criteria` (object); Score needs exactly 6 levels.
Known risks: slower runs (local), fewer facts per page, weaker reports. Accepted for the buildout.
Jev is new (released Sep 15, 2026, early access). Exact Ollama model is picked when the adapter is built (Thu Dec 10).
