"""Human-in-the-loop gate.

TODO(day 5): when JobRequest.human_in_loop is true, interrupt after planning (LangGraph interrupt),
show brief + subagents + questions_for_user in the CLI, resume with confirm / edits (planner_revise prompt).
With no response the job stays paused as `awaiting_confirmation`; it never proceeds on defaults by itself.
When false, record assumptions and continue.
"""
