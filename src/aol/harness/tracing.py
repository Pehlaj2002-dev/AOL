"""Step logging to `agent_steps` (FR12) and structured logs.

TODO(day 4): record(job_id, step, name, prompt_ref, model, input, output, tokens, cost, latency).
Use structlog bound with job_id and step_id. Totals come from the `job_usage` view, never stored copies.
"""
