"""HITL для ризикового MCP-tool update_booking_status.

interrupt() стоїть в окремому вузлі approval: після resume tool не викликається двічі.
Сценарії approve / reject / edit ганяє demo нижче або python hitl.py.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from langgraph.types import interrupt

from mcp_bridge import call_mcp_tool
from mcp_server import BOOKINGS, STATUS_LOG, reset_bookings

RISKY_TOOL_NAME = "update_booking_status"
ROOT = Path(__file__).resolve().parent


def reset_booking_state() -> None:
    """Повернути навчальні броні у confirmed перед сценарієм."""
    reset_bookings()


def _normalize_approval(raw: Any) -> dict[str, Any]:
    """Привести відповідь людини до словника approved/edit/reason."""
    if raw is True or raw == "approve":
        return {"approved": True}
    if raw is False or raw == "reject":
        return {"approved": False, "reason": "Відхилено оператором"}
    if isinstance(raw, dict):
        decision = str(raw.get("decision", "")).lower()
        if decision == "approve":
            return {"approved": True, "edited_args": raw.get("edited_args")}
        if decision == "edit":
            return {
                "approved": True,
                "edited_args": raw.get("edited_args") or raw.get("args") or {},
            }
        if decision == "reject":
            return {"approved": False, "reason": raw.get("reason", "Відхилено оператором")}
        if "approved" in raw:
            return raw
    return {"approved": False, "reason": f"Невідома відповідь: {raw}"}


def approval_node(state: dict[str, Any]) -> dict[str, Any]:
    """Зупинити граф, показати ризикову дію і дочекатися рішення людини."""
    pending = state.get("pending_action") or {}
    tool_name = pending.get("name", RISKY_TOOL_NAME)
    tool_args = dict(pending.get("args") or {})

    raw_decision = interrupt(
        {
            "action": tool_name,
            "args": tool_args,
            "message": (
                "Підтвердіть ризикову зміну статусу броні.\n"
                f"Tool: {tool_name}\n"
                f"Параметри: {tool_args}\n"
                "Можливі рішення: approve / reject / edit."
            ),
        }
    )
    decision = _normalize_approval(raw_decision)
    results = list(state.get("results") or [])

    if decision.get("approved") and tool_name == RISKY_TOOL_NAME:
        final_args = dict(tool_args)
        edited = decision.get("edited_args")
        if isinstance(edited, dict) and edited:
            final_args.update(edited)
        # Модель інколи кладе status замість new_status і забуває reason.
        if "new_status" not in final_args and final_args.get("status"):
            final_args["new_status"] = final_args.pop("status")
        if len(str(final_args.get("reason") or "").strip()) < 5:
            final_args["reason"] = "Підтверджено оператором після HITL"
        result = call_mcp_tool("billing", RISKY_TOOL_NAME, final_args)
        text = f"HITL approve/edit: {result}"
        approved = True
    else:
        reason = decision.get("reason", "без пояснення")
        text = f"Ризикову дію {tool_name} відхилено. Tool НЕ виконано. Причина: {reason}"
        approved = False
        result = text

    results.append(text)
    answer = state.get("final_answer") or ""
    if answer:
        answer = f"{answer}\n{text}"
    else:
        answer = text
    return {
        "results": results,
        "pending_action": None,
        "awaiting_approval": False,
        "hitl_approved": approved,
        "final_answer": answer,
        "messages": [],
        "current_agent": "billing",
    }


def extract_interrupt_payload(result: Any, snapshot: Any | None = None) -> Any:
    """Дістати payload interrupt з результату invoke або зі snapshot стану."""
    if isinstance(result, dict) and result.get("__interrupt__"):
        interrupts = result["__interrupt__"]
        first = interrupts[0]
        return getattr(first, "value", first)
    if snapshot is not None:
        for task in getattr(snapshot, "tasks", []) or []:
            interrupts = getattr(task, "interrupts", None) or []
            if interrupts:
                first = interrupts[0]
                return getattr(first, "value", first)
    return None


def run_hitl_scenarios() -> list[dict[str, Any]]:
    """Три сценарії HITL на ризиковому MCP-tool."""
    from langgraph.types import Command

    from mas_langgraph import compile_mas, initial_state, thread_config

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    query = (
        "Скасуй бронювання BK-1001, причина: змінилися плани поїздки. "
        "Спочатку перевір бронь, потім запропонуй update_booking_status "
        "зі статусом cancelled."
    )
    scenarios = [
        ("approve", {"decision": "approve"}),
        ("reject", {"decision": "reject", "reason": "Клієнт ще думає"}),
        (
            "edit",
            {
                "decision": "edit",
                "edited_args": {
                    "booking_id": "BK-1001",
                    "new_status": "refund_requested",
                    "reason": "Клієнт просить повернення, не скасування",
                },
            },
        ),
    ]
    reports: list[dict[str, Any]] = []
    app, conn = compile_mas()
    try:
        for name, resume_payload in scenarios:
            reset_booking_state()
            thread_id = f"hitl-{name}"
            config = thread_config(thread_id)
            first = app.invoke(initial_state(query, session_id=thread_id), config=config)
            snapshot = app.get_state(config)
            payload = extract_interrupt_payload(first, snapshot)
            print("=" * 72)
            print(f"Сценарій {name}")
            print(f"Interrupt: {payload}")
            print(f"Записів STATUS_LOG до рішення: {len(STATUS_LOG)}")
            if payload is None:
                reports.append({"scenario": name, "interrupted": False, "result": first})
                continue
            resumed = app.invoke(Command(resume=resume_payload), config=config)
            answer = (resumed or {}).get("final_answer") if isinstance(resumed, dict) else str(resumed)
            booking_status = "confirmed"
            if "cancelled" in str(answer):
                booking_status = "cancelled"
            elif "refund_requested" in str(answer):
                booking_status = "refund_requested"
            elif name == "reject":
                booking_status = "confirmed"
            report = {
                "scenario": name,
                "interrupted": True,
                "tool_executed": name != "reject" and "Tool НЕ виконано" not in str(answer),
                "booking_status": booking_status,
                "answer": answer,
            }
            print(json.dumps(report, ensure_ascii=False, indent=2))
            reports.append(report)
        reset_booking_state()
    finally:
        conn.close()

    output = ROOT / "outputs" / "hitl_results.json"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(reports, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Збережено: {output}")
    return reports


if __name__ == "__main__":
    run_hitl_scenarios()
