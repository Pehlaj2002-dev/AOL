-- AOL V1 initial schema. Normalised (3NF): one fact in one place, join tables for many-to-many,
-- constraints in the database, core fields as columns (JSONB only for snapshots and raw payloads).

create extension if not exists vector;
create extension if not exists pgcrypto;

-- ---------- Types ----------
create type job_depth as enum ('quick', 'standard', 'deep');
create type job_status as enum ('planning', 'awaiting_confirmation', 'researching', 'writing',
                                'verifying', 'done', 'failed');
create type fetch_status as enum ('ok', 'needs_render', 'blocked', 'robots_disallowed',
                                  'unsupported_content', 'error');
create type coverage_status as enum ('pending', 'answered', 'thin', 'conflicting', 'empty');
create type sentence_section as enum ('lead', 'facts', 'inferences', 'recommendations',
                                      'couldnt_verify', 'assumptions');
create type sentence_verdict as enum ('pending', 'supported', 'rewritten', 'removed');
create type step_type as enum ('model', 'tool', 'node', 'hitl');

-- ---------- Jobs and plans ----------
create table jobs (
  id               uuid primary key default gen_random_uuid(),
  question         text not null,
  depth            job_depth not null default 'standard',
  human_in_loop    boolean not null default false,
  context          jsonb not null default '{}'::jsonb,
  status           job_status not null default 'planning',
  error            text,
  created_at       timestamptz not null default now(),
  updated_at       timestamptz not null default now()
);

-- Each planner output or user edit is a new version; the job uses the latest confirmed one.
create table plans (
  id               uuid primary key default gen_random_uuid(),
  job_id           uuid not null references jobs(id) on delete cascade,
  version          int not null check (version >= 1),
  brief            jsonb not null,           -- goal, subject, scope, required_findings (snapshot)
  synthesis_questions jsonb not null default '[]'::jsonb,
  assumptions      jsonb not null default '[]'::jsonb,
  confirmed_by_user boolean not null default false,
  prompt_version   text not null,
  created_at       timestamptz not null default now(),
  unique (job_id, version)
);

create table subagents (
  id               uuid primary key default gen_random_uuid(),
  plan_id          uuid not null references plans(id) on delete cascade,
  key              text not null,            -- e.g. 'recent_events'
  title            text not null,
  objective        text not null,
  key_questions    jsonb not null,
  done_when        text not null,
  freshness_days   int not null check (freshness_days > 0),
  budget_share     numeric(4,3) not null check (budget_share > 0 and budget_share <= 1),
  reuse_memory     boolean not null default false,
  coverage         coverage_status not null default 'pending',
  extra_round_used boolean not null default false,
  unique (plan_id, key)
);

-- ---------- Sources ----------
create table domains (
  id               uuid primary key default gen_random_uuid(),
  host             text not null unique,
  quality_score    numeric(3,2) check (quality_score between 0 and 1),
  blocked          boolean not null default false
);

create table pages (
  id               uuid primary key default gen_random_uuid(),
  url              text not null unique,
  domain_id        uuid not null references domains(id),
  created_at       timestamptz not null default now()
);

-- Every fetch is a snapshot; the page cache = latest ok snapshot younger than 7 days.
create table page_snapshots (
  id               uuid primary key default gen_random_uuid(),
  page_id          uuid not null references pages(id) on delete cascade,
  fetched_at       timestamptz not null default now(),
  http_status      int,
  status           fetch_status not null,
  via              text not null default 'fetch' check (via in ('fetch', 'render', 'provider_extract')),
  content_hash     text,
  title            text,
  published_at     date,
  text             text                      -- clean text, never raw HTML
);

-- ---------- Facts ----------
create table facts (
  id               uuid primary key default gen_random_uuid(),
  snapshot_id      uuid not null references page_snapshots(id) on delete cascade,
  statement        text not null,
  quote            text not null,
  quote_start      int not null check (quote_start >= 0),
  quote_end        int not null,
  event_date       text,                     -- YYYY, YYYY-MM or YYYY-MM-DD as the page gives it
  created_at       timestamptz not null default now(),
  check (quote_end > quote_start)
);

-- A fact can serve several angles; an angle has many facts.
create table subagent_facts (
  subagent_id      uuid not null references subagents(id) on delete cascade,
  fact_id          uuid not null references facts(id) on delete cascade,
  primary key (subagent_id, fact_id)
);

create table fact_embeddings (
  fact_id          uuid primary key references facts(id) on delete cascade,
  model            text not null,
  embedding        vector(1536) not null
);

create table angle_notes (
  id               uuid primary key default gen_random_uuid(),
  subagent_id      uuid not null unique references subagents(id) on delete cascade,
  takeaway         text not null,
  inferences       jsonb not null default '[]'::jsonb,
  gaps             jsonb not null default '[]'::jsonb,
  created_at       timestamptz not null default now()
);

-- ---------- Reports ----------
create table reports (
  id               uuid primary key default gen_random_uuid(),
  job_id           uuid not null references jobs(id) on delete cascade,
  version          int not null default 1,
  title            text not null,
  markdown         text,
  flagged          boolean not null default false,
  flag_reason      text,
  brief_check      jsonb,
  prompt_version   text not null,
  created_at       timestamptz not null default now(),
  unique (job_id, version)
);

create table report_sentences (
  id               uuid primary key default gen_random_uuid(),
  report_id        uuid not null references reports(id) on delete cascade,
  position         int not null,
  section          sentence_section not null,
  text             text not null,
  verdict          sentence_verdict not null default 'pending',
  judge_problem    text,
  unique (report_id, position)
);

create table sentence_citations (
  sentence_id      uuid not null references report_sentences(id) on delete cascade,
  fact_id          uuid not null references facts(id),
  primary key (sentence_id, fact_id)
);

-- ---------- Tracing ----------
create table agent_steps (
  id               uuid primary key default gen_random_uuid(),
  job_id           uuid not null references jobs(id) on delete cascade,
  subagent_id      uuid references subagents(id) on delete set null,
  step             step_type not null,
  name             text not null,            -- tool name, node name or prompt name
  prompt_version   text,
  model            text,
  input            jsonb,
  output           jsonb,
  status           text,
  tokens_in        int not null default 0,
  tokens_out       int not null default 0,
  cost_usd         numeric(10,6) not null default 0,
  latency_ms       int,
  created_at       timestamptz not null default now()
);

-- ---------- Indexes (every FK + common lookups) ----------
create index on plans (job_id);
create index on subagents (plan_id);
create index on pages (domain_id);
create index on page_snapshots (page_id, fetched_at desc);
create index on page_snapshots (content_hash);
create index on facts (snapshot_id);
create index on subagent_facts (fact_id);
create index on fact_embeddings using hnsw (embedding vector_cosine_ops);
create index on reports (job_id);
create index on report_sentences (report_id);
create index on sentence_citations (fact_id);
create index on agent_steps (job_id, created_at);
create index on agent_steps (subagent_id);

-- ---------- Derived views (no duplicated totals) ----------
create view job_usage as
select job_id,
       count(*)                          as steps,
       sum(tokens_in)                    as tokens_in,
       sum(tokens_out)                   as tokens_out,
       sum(cost_usd)                     as cost_usd,
       count(*) filter (where step = 'tool') as tool_calls
from agent_steps
group by job_id;

create view latest_snapshots as
select distinct on (page_id) *
from page_snapshots
where status = 'ok'
order by page_id, fetched_at desc;

-- ---------- updated_at ----------
create function set_updated_at() returns trigger language plpgsql as $$
begin new.updated_at = now(); return new; end $$;
create trigger jobs_updated_at before update on jobs
for each row execute function set_updated_at();

-- ---------- Row-level security: service role only in V1 ----------
alter table jobs enable row level security;
alter table plans enable row level security;
alter table subagents enable row level security;
alter table domains enable row level security;
alter table pages enable row level security;
alter table page_snapshots enable row level security;
alter table facts enable row level security;
alter table subagent_facts enable row level security;
alter table fact_embeddings enable row level security;
alter table angle_notes enable row level security;
alter table reports enable row level security;
alter table report_sentences enable row level security;
alter table sentence_citations enable row level security;
alter table agent_steps enable row level security;
