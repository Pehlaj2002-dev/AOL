"""The research graph (LangGraph). Stages follow docs/PRD.md §3.

TODO(day 4-7): implement nodes and wire them:
    fill_slots → plan → [hitl_confirm if human_in_loop] → plan_check → research (parallel per subagent)
    → coverage (+1 gap round) → angle_notes → write → verify (rewrite once) → brief_check → save
Use the Postgres checkpointer so a crashed job resumes (FR13) and `interrupt()` for HITL (FR4).
"""

NODES = (
    "fill_slots",
    "plan",
    "hitl_confirm",
    "plan_check",
    "research",
    "coverage",
    "angle_notes",
    "write",
    "verify",
    "brief_check",
    "save",
)
