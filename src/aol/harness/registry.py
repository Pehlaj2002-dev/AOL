"""Tool registry: MCP client that discovers tools, validates arguments, applies timeouts and retries.

TODO(day 2): connect to `aol-mcp` over stdio (mcp.client.stdio), list tools, call_tool() with the
per-job Budget checks (de-dup URLs, repeat-query guard, max 5 parallel calls) before every call.
"""
