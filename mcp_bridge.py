"""Виклик локального MCP. Перед сервером завжди ганяю tool_guardrail."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from typing import Any

from langchain_mcp_adapters.client import MultiServerMCPClient

from guardrails import tool_guardrail
from observability import TraceRecorder

ROOT = Path(__file__).resolve().parent
SERVER = ROOT / "mcp_server.py"

MCP_TOOL_NAMES = {
    "get_booking",
    "check_payment",
    "update_booking_status",
    "search_faq",
    "estimate_cancellation",
}


def _client() -> MultiServerMCPClient:
    return MultiServerMCPClient(
        {
            "travel": {
                "transport": "stdio",
                "command": sys.executable,
                "args": [str(SERVER.resolve())],
            }
        }
    )


def _tool_text(result: Any) -> str:
    """Нормалізувати відповідь MCP tool до рядка."""
    if isinstance(result, str):
        return result
    if isinstance(result, tuple) and result:
        structured = result[1] if len(result) > 1 else None
        if isinstance(structured, dict) and "result" in structured:
            return str(structured["result"])
        result = result[0]
    if isinstance(result, list):
        parts = []
        for item in result:
            if isinstance(item, dict) and "text" in item:
                parts.append(str(item["text"]))
            else:
                text = getattr(item, "text", None)
                parts.append(str(text if text is not None else item))
        return "\n".join(parts)
    content = getattr(result, "content", None)
    if content is not None:
        return _tool_text(content)
    return str(result)


async def call_mcp_tool_async(
    agent_name: str,
    tool_name: str,
    args: dict[str, Any],
    trace: TraceRecorder | None = None,
) -> str:
    """Викликати MCP tool після перевірки прав агента."""
    allowed, message = tool_guardrail(agent_name, tool_name, args)
    if trace:
        trace.span("tool_guardrail", agent=agent_name, tool=tool_name, allowed=allowed, detail=message)
    if not allowed:
        return message

    client = _client()
    tools = await client.get_tools(server_name="travel")
    matched = next((tool for tool in tools if tool.name == tool_name), None)
    if matched is None:
        return f"MCP-сервер не надав tool {tool_name}."
    raw = await matched.ainvoke(args)
    text = _tool_text(raw)
    if trace:
        trace.span("mcp_tool", agent=agent_name, tool=tool_name, args=args, result=text[:500])
    return text


def call_mcp_tool(
    agent_name: str,
    tool_name: str,
    args: dict[str, Any],
    trace: TraceRecorder | None = None,
) -> str:
    """Синхронна обгортка для вузлів LangGraph і CrewAI tools."""
    return asyncio.run(call_mcp_tool_async(agent_name, tool_name, args, trace))


async def list_mcp_tools_async() -> list[str]:
    """Повернути імена tools, які реально віддає MCP-сервер."""
    tools = await _client().get_tools(server_name="travel")
    return [tool.name for tool in tools]


async def load_mcp_resource_async(uri: str) -> str:
    """Прочитати MCP resource через той самий stdio-клієнт."""
    client = _client()
    blobs = await client.get_resources(server_name="travel", uris=uri)
    parts = []
    for blob in blobs or []:
        data = getattr(blob, "data", None) or getattr(blob, "as_string", lambda: None)()
        if callable(data):
            data = data()
        parts.append(str(data if data is not None else blob))
    return "\n".join(parts)
