# 0001: All tools run in our own MCP server

- Status: accepted
- Date: 2026-12-07

## Context
The agent needs search, fetch, render, fact extraction, coverage and memory tools. Other AOL services and
external agents (e.g. Claude) may want the same tools later.

## Decision
Build an MCP server from scratch (`src/aol/mcp_server`) that exposes every tool. The harness is an MCP client.
stdio transport in V1; streamable HTTP when the API ships.

## Consequences
- Tools are reusable by any MCP client; one place enforces robots.txt, SSRF, cache and timeouts.
- One extra hop per call; per-job limits must still live in the harness, which knows the job.
- Tool contracts (`ToolResult`) must stay stable; changes need a version note.
