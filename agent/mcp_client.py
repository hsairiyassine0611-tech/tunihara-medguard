"""How the agent talks to CNAMQuotaMCP: over HTTP (JSON-RPC, normal case) or in memory (tests)."""
import json
import os
from contextlib import asynccontextmanager

from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client


class _HttpMCP:
    def __init__(self, session: ClientSession):
        self.session = session

    async def read(self, uri: str) -> dict:
        result = await self.session.read_resource(uri)
        return json.loads(result.contents[0].text)

    async def call(self, tool: str, **arguments) -> dict:
        result = await self.session.call_tool(tool, arguments)
        if result.isError:
            raise RuntimeError(f"MCP tool {tool} failed: {result.content[0].text}")
        return result.structuredContent or json.loads(result.content[0].text)


class _InProcessMCP:
    def __init__(self, server):
        self.server = server

    async def read(self, uri: str) -> dict:
        return json.loads((await self.server.read_resource(uri))[0].content)

    async def call(self, tool: str, **arguments) -> dict:
        out = await self.server.call_tool(tool, arguments)
        return out if isinstance(out, dict) else json.loads(out[0].text)


@asynccontextmanager
async def open_mcp():
    """Yields an object with async read(uri) and call(tool, **args)."""
    url = os.environ.get("MCP_SERVER_URL")
    if url:
        async with streamablehttp_client(url) as (read_stream, write_stream, _):
            async with ClientSession(read_stream, write_stream) as session:
                await session.initialize()
                yield _HttpMCP(session)
    else:
        from mcp_server.cnam_quota_mcp import mcp as server  # same tools, no network (tests)
        yield _InProcessMCP(server)
