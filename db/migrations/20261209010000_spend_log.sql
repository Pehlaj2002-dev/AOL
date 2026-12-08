-- Spend caps across jobs (ADR 0008): every paid call adds a row; the daily and total caps add them up.
-- Separate from agent_steps because `aol tool` calls run without a job, and the caps must count them too.
create table spend_log (
  id          uuid primary key default gen_random_uuid(),
  at          timestamptz not null default now(),
  kind        text not null check (kind in ('model', 'search', 'other')),
  name        text not null,                  -- tool or model name
  cost_usd    numeric(10,6) not null default 0 check (cost_usd >= 0),
  searches    int not null default 0 check (searches >= 0),
  job_id      uuid references jobs(id) on delete set null
);

create index on spend_log (at);
