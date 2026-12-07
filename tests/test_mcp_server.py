from aol.mcp_server.server import mcp


async def test_server_imports_and_registers_tools() -> None:
    names = {tool.name for tool in await mcp.list_tools()}
    assert {"search", "fetch"} <= names
