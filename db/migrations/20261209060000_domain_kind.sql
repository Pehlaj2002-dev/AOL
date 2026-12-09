-- What kind of site each domain is, labelled once by the decision model the first time one of its pages is
-- used for facts (mcp_server/tools/sources.py). The writer and the report use it to tell strong sources from
-- weak ones without any hand-kept list of sites. Null: not labelled yet.
alter table domains add column if not exists kind text
  check (kind in ('official', 'news', 'research', 'reference', 'organization',
                  'education', 'blog', 'user_generated', 'unknown'));
