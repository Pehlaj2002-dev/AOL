"""Model adapter: OpenRouter by tier, JSON validation, one retry, fallback model.

TODO(day 3): implement with the `openai` client (base_url="https://openrouter.ai/api/v1").
- complete_json(prompt: Prompt, schema: type[BaseModel], **values) -> BaseModel
  1. call the tier's model; 2. validate against `schema`; 3. on failure send the validation error back once;
  4. on a second failure or a provider error use AOL_MODEL_FALLBACK; 5. log every call via tracing.
- Never put raw page text in agent-tier calls (AGENTS.md rule 4).
"""
