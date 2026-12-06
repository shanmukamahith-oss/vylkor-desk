"""MCP stdio entry point. The HTTP and stdio transports share the action policy."""
import asyncio
import json
import os
from typing import Any

from dotenv import load_dotenv
from mcp import types
from mcp.server import Server
from mcp.server.stdio import stdio_server

from . import TOOLS
from .schema import COMPLAINT_STEPS


async def main() -> None:
    from backend.service import Desk, DeskError
    from backend.storage import configured_store

    load_dotenv(".env")
    server: Server[Any] = Server("vylkor-desk-actions")
    desk = Desk(configured_store())
    sid = os.getenv("VYLKOR_MCP_SESSION_ID")
    if not sid or not await desk.authorize(sid, os.getenv("VYLKOR_MCP_SESSION_TOKEN", "")):
        raise RuntimeError("Use an existing authenticated service session and its capability.")
    if not (await desk.store.get(sid)).get("customerUid"):
        raise RuntimeError("The service session requires a customer identity.")

    @server.list_tools()  # type: ignore[no-untyped-call,untyped-decorator]
    async def list_tools() -> list[types.Tool]:
        return [types.Tool(name=name, description=item["description"], inputSchema=item["parameters"])
                for name, item in TOOLS.items() if name not in COMPLAINT_STEPS]

    @server.call_tool()  # type: ignore[untyped-decorator]
    async def call_tool(name: str, arguments: dict[str, Any]) -> types.CallToolResult:
        try:
            result = await desk.invoke(sid, name, arguments)
        except (DeskError, ValueError) as exc:
            return types.CallToolResult(isError=True, content=[types.TextContent(type="text", text=str(exc))])
        return types.CallToolResult(
            isError=result.get("success") is False,
            content=[types.TextContent(type="text", text=json.dumps(result, ensure_ascii=False))], structuredContent=result)

    async with stdio_server() as (read, write):
        await server.run(read, write, server.create_initialization_options())


if __name__ == "__main__":
    asyncio.run(main())
