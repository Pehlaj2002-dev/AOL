# 0003: The planner decides the sub-agents; no fixed templates

- Status: accepted
- Date: 2026-12-07

## Context
Fixed angle templates give consistency but narrow coverage and do not fit an open, any-topic tool.

## Decision
A strong-tier LLM planner (`prompts/planner.md`) reads each request and decides the sub-agents, with a
self-check (blind-spot pass, overlap, specificity) and code validation. Judgements go to synthesis questions for
the writer, not to sub-agents. Human-in-the-loop optionally confirms or edits the plan.

## Consequences
- Coverage adapts to each question; quality depends on the planner prompt and model.
- Angle recall in evals is the guard against regressions.
