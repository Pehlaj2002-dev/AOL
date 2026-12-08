-- Piece 4: keep everything a fetch reports, so a cached page comes back exactly as it was read.
--   final_url        where redirects ended: the page the text actually came from (null if not redirected)
--   detail           the reason line for the status, e.g. "site refused the request (HTTP 403)"
--   injection_flags  prompt-injection patterns found in the text (ADR 0007); empty if none

alter table page_snapshots
  add column final_url       text,
  add column detail          text,
  add column injection_flags text[] not null default '{}';
