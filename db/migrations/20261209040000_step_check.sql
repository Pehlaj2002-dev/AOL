-- Harness checks (a refused tool call, a wait for the model lock) are saved to agent_steps too (S1-15).
alter type step_type add value if not exists 'check';
