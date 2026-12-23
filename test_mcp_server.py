"""Асинхронні тести MCP: tools, resources і prompts."""

from __future__ import annotations

import json

import pytest

from mcp_server import mcp, reset_bookings


@pytest.fixture(autouse=True)
def _restore_bookings():
    """Повернути навчальні статуси після тестів, що змінюють бронь."""
    reset_bookings()
    yield
    reset_bookings()


def _tool_text(result) -> str:
    """Дістати JSON-текст із відповіді FastMCP call_tool."""
    if isinstance(result, tuple) and result:
        # mcp 1.30 повертає (content_blocks, structured_dict)
        structured = result[1] if len(result) > 1 else None
        if isinstance(structured, dict) and "result" in structured:
            return str(structured["result"])
        result = result[0]
    if isinstance(result, str):
        return result
    if isinstance(result, dict):
        if "result" in result and isinstance(result["result"], str):
            return result["result"]
        return json.dumps(result, ensure_ascii=False)
    parts = []
    for item in result or []:
        text = getattr(item, "text", None)
        if text:
            parts.append(text)
        elif isinstance(item, dict) and item.get("text"):
            parts.append(str(item["text"]))
        else:
            parts.append(str(item))
    return "\n".join(parts)


@pytest.mark.asyncio
async def test_list_tools_contains_required_names():
    tools = await mcp.list_tools()
    names = {tool.name for tool in tools}
    assert {"get_booking", "check_payment", "update_booking_status", "search_faq", "estimate_cancellation"} <= names
    assert len(names) >= 5


@pytest.mark.asyncio
async def test_get_booking_hides_pii():
    raw = await mcp.call_tool("get_booking", {"booking_id": "BK-1001"})
    payload = json.loads(_tool_text(raw))
    assert payload["status"] == "confirmed"
    assert payload["city"] == "Львів"
    assert "customer_email" not in payload
    assert "customer_phone" not in payload


@pytest.mark.asyncio
async def test_get_booking_rejects_bad_id():
    raw = await mcp.call_tool("get_booking", {"booking_id": "ORDER-1"})
    payload = json.loads(_tool_text(raw))
    assert "error" in payload


@pytest.mark.asyncio
async def test_check_payment_completed():
    raw = await mcp.call_tool("check_payment", {"payment_id": "PAY-1001"})
    payload = json.loads(_tool_text(raw))
    assert payload["status"] == "completed"
    assert payload["amount"] == 3200.0


@pytest.mark.asyncio
async def test_update_booking_status_and_validation():
    bad = await mcp.call_tool(
        "update_booking_status",
        {"booking_id": "BK-1001", "new_status": "cancelled", "reason": "ні"},
    )
    assert "error" in json.loads(_tool_text(bad))

    ok = await mcp.call_tool(
        "update_booking_status",
        {"booking_id": "BK-1002", "new_status": "cancelled", "reason": "Змінилися плани"},
    )
    payload = json.loads(_tool_text(ok))
    assert payload["ok"] is True
    assert payload["new_status"] == "cancelled"


@pytest.mark.asyncio
async def test_list_and_read_resources():
    resources = await mcp.list_resources()
    uris = {str(item.uri) for item in resources}
    assert any(uri.startswith("faq://general") for uri in uris)

    templates = await mcp.list_resource_templates()
    template_uris = {str(item.uriTemplate) for item in templates}
    assert any("booking://" in uri for uri in template_uris)

    faq = await mcp.read_resource("faq://general")
    faq_text = " ".join(getattr(item, "content", str(item)) for item in faq)
    assert "Безкоштовне" in faq_text or "скасув" in faq_text.lower()

    booking = await mcp.read_resource("booking://BK-1001")
    booking_text = " ".join(getattr(item, "content", str(item)) for item in booking)
    assert "BK-1001" in booking_text
    assert "traveler@example.com" not in booking_text


@pytest.mark.asyncio
async def test_list_and_get_prompt():
    prompts = await mcp.list_prompts()
    names = {prompt.name for prompt in prompts}
    assert "travel_reply" in names

    rendered = await mcp.get_prompt(
        "travel_reply",
        {"name": "Олена", "issue": "Чи можна скасувати BK-1001?", "tone": "ввічливий"},
    )
    text = str(rendered)
    assert "Олена" in text
    assert "BK-1001" in text
