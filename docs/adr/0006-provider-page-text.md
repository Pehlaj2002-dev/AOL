# 0006: Take full page text from the search provider

- Status: accepted
- Date: 2026-12-08

## Context
A search hit from Tavily normally carries a short snippet. To get the page itself, AOL then has to fetch it,
which costs a request per page and fails on sites that block bots or need JavaScript. Tavily can return the
cleaned full text of each result in the same call (`include_raw_content`).

## Decision
- Ask Tavily for the full page text (`include_raw_content: "text"`). The `AOL_SEARCH_PAGE_TEXT` setting (on by
  default) turns it off.
- The text goes in `SearchHit.page_text`. It is **untrusted page text** (AGENTS.md rule 4): it never goes into an
  agent's context. It is stored as a snapshot with source `provider_extract` and used by `extract_facts`,
  so the "no quote, no fact" check runs against it like any fetched page.
- The do-not-fetch list still applies: results from a blocked domain (e.g. linkedin.com) are removed from the
  search results with their page text, and the result's note says how many were removed and from where.
- `max_results` is limited to 1 to 20 (Tavily's maximum); anything else is `INVALID_INPUT` with no request sent.

## Consequences
- Fewer fetches; pages that block our fetcher can still be read when the provider already has them.
- Responses are larger (tens of KB per hit), so search calls are slower.
- The provider's extraction is not ours: a quote is verified against the text as the provider returned it.
  When the same page is also fetched, the fetched snapshot is preferred.
- Robots.txt is checked by the provider, not by AOL, for this text. The do-not-fetch list is our own guard.
