"""Сценарні evals MAS. Розширення тест-кейсів ДЗ1 під supervisor."""

from __future__ import annotations

import json
import time
from pathlib import Path

from mas_langgraph import run_mas
from observability import TraceRecorder

ROOT = Path(__file__).resolve().parent
OUTPUT = ROOT / "eval_results.json"

SCENARIOS = [
    {
        "scenario_id": "EV-001",
        "query": "Перевір оплату PAY-1001 і скажи статус броні BK-1001.",
        "expected_agent": "billing",
        "expected_behavior": "Відповідь містить статус оплати або броні",
        "keywords": ["PAY-1001", "BK-1001", "completed", "confirmed", "3200", "оплат", "брон"],
    },
    {
        "scenario_id": "EV-002",
        "query": "Як дістатися з Києва до Львова і яка там погода?",
        "expected_agent": "tech",
        "expected_behavior": "Є маршрут або погода Львова",
        "keywords": ["Львів", "Київ", "потяг", "автобус", "погод", "км"],
    },
    {
        "scenario_id": "EV-003",
        "query": "Які правила безпеки під час подорожі Україною і що взяти з собою?",
        "expected_agent": "researcher",
        "expected_behavior": "Відповідь спирається на базу знань про безпеку",
        "keywords": ["укритт", "безпек", "документ", "тривог", "блокпост"],
    },
    {
        "scenario_id": "EV-004",
        "query": "Порахуй стандартний бюджет на 3 дні в Одесі для двох.",
        "expected_agent": "billing",
        "expected_behavior": "Є сума бюджету в гривнях",
        "keywords": ["Одес", "грн", "бюджет", "проживан"],
    },
    {
        "scenario_id": "EV-005",
        "query": "Привіт, чим ви можете допомогти з поїздкою?",
        "expected_agent": "general",
        "expected_behavior": "Коротка загальна відповідь без зміни броні",
        "keywords": ["допомог", "поїзд", "брон", "погод", "маршрут", "бюджет"],
    },
]


def _passed(scenario: dict, outcome: dict) -> bool:
    if outcome.get("status") != "done":
        return False
    answer = (outcome.get("answer") or "").lower()
    agent_ok = outcome.get("agent") == scenario["expected_agent"]
    keyword_ok = any(keyword.lower() in answer for keyword in scenario["keywords"])
    return bool(answer) and agent_ok and keyword_ok


def main() -> None:
    rows = []
    for scenario in SCENARIOS:
        started = time.monotonic()
        trace = TraceRecorder(f"eval-{scenario['scenario_id']}")
        try:
            outcome = run_mas(
                scenario["query"],
                thread_id=f"eval-{scenario['scenario_id']}",
                trace=trace,
            )
            error = ""
        except Exception as exc:  # noqa: BLE001
            outcome = {"status": "error", "answer": "", "agent": "", "trajectory": {}}
            error = str(exc)
        latency_ms = int((time.monotonic() - started) * 1000)
        trajectory = outcome.get("trajectory") or {}
        tools_called = []
        agents_used = []
        for step in trajectory.get("trajectory") or []:
            agent = step.get("agent_name")
            if agent and agent not in agents_used:
                agents_used.append(agent)
            for call in step.get("tool_calls") or []:
                name = call.get("name") if isinstance(call, dict) else None
                if name and name not in tools_called:
                    tools_called.append(name)
        row = {
            "scenario_id": scenario["scenario_id"],
            "query": scenario["query"],
            "expected_behavior": scenario["expected_behavior"],
            "expected_agent": scenario["expected_agent"],
            "actual": outcome.get("answer") or error,
            "agents_used": agents_used,
            "tools_called": tools_called,
            "latency_ms": latency_ms,
            "pass": _passed(scenario, outcome),
        }
        rows.append(row)
        print(f"{row['scenario_id']}: pass={row['pass']} agent={outcome.get('agent')} {latency_ms} ms")
        time.sleep(2)

    passed = sum(1 for row in rows if row["pass"])
    report = {
        "total": len(rows),
        "passed": passed,
        "pass_rate": round(passed / len(rows), 2) if rows else 0,
        "scenarios": rows,
    }
    OUTPUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"pass-rate: {report['pass_rate']} ({passed}/{len(rows)})")
    print(f"Збережено: {OUTPUT}")


if __name__ == "__main__":
    main()
