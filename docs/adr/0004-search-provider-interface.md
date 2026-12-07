# 0004: Search behind a provider interface (Tavily and Brave)

- Status: accepted
- Date: 2026-12-07

## Context
Fetching google.com directly is blocked and against its terms; Google's Custom Search JSON API is closed to new
customers and ends on 2027-01-01. Tavily and Brave both offer official APIs with free tiers.

## Decision
`search` uses a `SearchProvider` interface with Tavily and Brave implementations, chosen by `AOL_SEARCH_PROVIDER`.
The eval baseline runs both; the better one becomes the default. Tavily's synthesized answer is always off and
its snippets are never used as quotes.

## Consequences
- Switching providers is a config change.
- Citation validity does not depend on the provider: facts come only from our own fetched snapshots.
