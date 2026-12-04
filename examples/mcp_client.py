"""Minimal MCP client: start the bridge over stdio, list tools, read the session state.

Run: uv run python examples/mcp_client.py   (add VCDS_BRIDGE_BACKEND=sim to try it without VCDS)
"""
import json
import os
import shutil

import anyio
from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client


async def main() -> None:
    server = StdioServerParameters(command=shutil.which("vcds-bridge-mcp") or "vcds-bridge-mcp", env=dict(os.environ))
    async with stdio_client(server) as (read, write):
        async with ClientSession(read, write) as session:
            info = await session.initialize()
            print("server:", info.server_info.name, info.server_info.version)
            tools = await session.list_tools()
            print("tools:", ", ".join(t.name for t in tools.tools))
            status = await session.call_tool("vcds_status", {})
            print(json.dumps(status.structured_content, indent=2))


if __name__ == "__main__":
    anyio.run(main)
