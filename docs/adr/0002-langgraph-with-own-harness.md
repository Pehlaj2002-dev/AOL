# 0002: LangGraph for orchestration, our own runtime harness

- Status: accepted (storage location superseded by 0005: plain Postgres, not Supabase)
- Date: 2026-12-07

## Context
We need checkpoints, interrupts for human-in-the-loop, parallel branches, and resume after crashes.

## Decision
Use LangGraph for the graph, state and checkpointer (Postgres on Supabase). Write our own harness for tool
registry, budgets, context building, model adapter, tracing and loop guards.

## Consequences
- Interrupt/resume and checkpoints come for free.
- The harness is ours to test and evolve; it must wrap every node and tool call.
