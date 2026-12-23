"""Plan-and-Execute для billing-агента: planner → executor → replanner.

Перевикористовує підхід ДЗ2, але tools уже туристичного billing-контуру:
бюджет, оплата, бронь і ризикова зміна статусу.
"""

from __future__ import annotations

import time
from typing import Any, Literal

from pydantic import BaseModel, Field

from llm import get_llm, message_text
from tools_legacy import estimate_trip_budget

BILLING_TOOL_HELP = (
    "- estimate_trip_budget — порахувати бюджет на місці;\n"
    "- check_payment — статус оплати PAY-XXXX;\n"
    "- get_booking — статус броні BK-XXXX;\n"
    "- estimate_cancellation — умови скасування без зміни статусу;\n"
    "- search_faq — правила оплати і скасування;\n"
    "- update_booking_status — ризикова зміна статусу, лише після HITL."
)


class Plan(BaseModel):
    """План виконання billing-задачі."""

    goal: str = Field(description="Головна ціль задачі")
    steps: list[str] = Field(description="2–5 конкретних кроків із назвою tool")


class ReplanDecision(BaseModel):
    """Рішення replanner: продовжити, перепланувати або завершити."""

    action: Literal["continue", "replan", "finish"] = Field(
        description="continue=наступний крок, replan=змінити залишок плану, finish=завершити"
    )
    updated_steps: list[str] | None = Field(default=None)
    reasoning: str = Field(description="Коротке пояснення українською")


_LLM = None
_PLANNER = None
_REPLANNER = None


def _ensure_llms() -> None:
    global _LLM, _PLANNER, _REPLANNER
    if _LLM is None:
        _LLM = get_llm()
        _PLANNER = _LLM.with_structured_output(Plan)
        _REPLANNER = _LLM.with_structured_output(ReplanDecision)


def invoke_with_retry(runnable: Any, payload: Any, attempts: int = 4) -> Any:
    """Повторити виклик LLM, якщо провайдер тимчасово обмежив квоту."""
    last_error: Exception | None = None
    for attempt in range(1, attempts + 1):
        try:
            return runnable.invoke(payload)
        except Exception as exc:  # noqa: BLE001
            last_error = exc
            text = str(exc).lower()
            retryable = any(marker in text for marker in ("429", "resource_exhausted", "rate", "timeout", "503"))
            if not retryable or attempt == attempts:
                raise
            time.sleep(2 * attempt)
    raise RuntimeError(f"LLM недоступний: {last_error}")


def make_plan(query: str) -> Plan:
    """Скласти план billing-агента через structured output."""
    _ensure_llms()
    prompt = (
        "Ти планувальник billing-агента туристичної підтримки.\n"
        f"Запит користувача: {query}\n"
        "Склади план із 2–4 конкретних кроків. Кожен крок має містити назву tool.\n"
        f"Доступні tools:\n{BILLING_TOOL_HELP}\n"
        "Не додавай update_booking_status, якщо клієнт не просить скасувати або змінити бронь.\n"
        "Поверни goal і steps."
    )
    plan = invoke_with_retry(_PLANNER, prompt)
    steps = [step.strip() for step in plan.steps if str(step).strip()]
    if not steps:
        steps = [f"Обробити запит: {query}"]
    return Plan(goal=plan.goal, steps=steps)


def replan(goal: str, plan: list[str], current_step: int, results: list[str]) -> ReplanDecision:
    """Оцінити прогрес billing-плану."""
    _ensure_llms()
    remaining = plan[current_step:]
    prompt = (
        "Ти replanner billing-агента.\n"
        f"Ціль: {goal}\n"
        f"План: {plan}\n"
        f"Виконано: {current_step}/{len(plan)}\n"
        f"Результати: {results}\n"
        f"Залишилось: {remaining}\n"
        "finish — лише якщо ціль досягнута;\n"
        "replan — якщо крок провалився;\n"
        "continue — якщо треба виконати наступний крок.\n"
        "Якщо зміну статусу відхилили, не пропонуй update_booking_status знову."
    )
    return invoke_with_retry(_REPLANNER, prompt)


def local_budget(args: dict[str, Any]) -> str:
    """Викликати Pydantic-tool бюджету з ДЗ1/ДЗ2."""
    try:
        return str(estimate_trip_budget.invoke(args))
    except Exception as exc:  # noqa: BLE001 — валідація має дійти до агента
        return f"Помилка валідації estimate_trip_budget: {exc}"


def draft_answer(query: str, results: list[str]) -> str:
    """Зібрати фінальну відповідь billing-агента з результатів кроків."""
    llm = get_llm()
    prompt = (
        "Ти billing-агент туристичної підтримки. Відповідай українською коротко.\n"
        "Спирайся лише на факти нижче. Не вигадуй статуси оплат і броней.\n"
        f"Запит: {query}\n"
        f"Результати:\n{chr(10).join(results)}"
    )
    response = invoke_with_retry(llm, prompt)
    return message_text(response)
