# Prompts

Every prompt the system sends lives here, never inline in code. Each file starts with a front-matter header:

```
---
name: planner
version: 1
tier: cheap | agent | strong
description: "one line"
---
```

Rules:
- Bump `version` on every change. `agent_steps` logs the prompt name and version for each call.
- Change a prompt only in a PR that pastes the eval diff (`uv run aol eval --tag <name>`).
- Placeholders use `{name}`; the harness fills them. Page text always arrives inside `<page>` tags and is
  treated as untrusted data.

| File | Stage | Tier |
| --- | --- | --- |
| fill_slots.md | 1. Fill slots | cheap |
| planner.md | 2. Plan | strong |
| planner_revise.md | 3. HITL edits, and the retry after a failed plan check | strong |
| subagent.md | 5. Research loop | agent |
| extract_facts.md | 5. Fact extraction (MCP tool) | cheap |
| angle_notes.md | 7. Angle notes (takeaway, cited facts, inferences, gaps) | agent |
| writer.md | 8. Write | strong |
| judge.md | 9. Verify (LLM judge) | cheap |
| brief_check.md | 10. Brief check | cheap |
| (none: questions in `mcp_server/tools/coverage.py`) | 6. Coverage check (Jev Choice + one yes/no per key question) | decision |
| decide_fallback.md | Any Jev question it is unsure about (harness/models.py) | cheap |
