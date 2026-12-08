-- Models run locally (Ollama) and cost nothing, so the dollar caps are gone (ADR 0008, updated).
-- The log now only counts usage: searches per day, for Tavily's free 1,000 a month.
alter table spend_log rename to usage_log;
alter index spend_log_at_idx rename to usage_log_at_idx;
alter table usage_log rename constraint spend_log_pkey to usage_log_pkey;
alter table usage_log drop column cost_usd;
