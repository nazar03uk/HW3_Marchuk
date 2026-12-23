"""Той самий туристичний кейс у CrewAI. Делегування у виконавців вимкнене."""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path
from typing import Any

from crewai import Agent, Crew, LLM, Process, Task
from crewai.mcp import MCPServerStdio, create_static_tool_filter
from crewai.tools import tool

from guardrails import input_guardrail, output_guardrail, reset_rate_limiter
from llm import get_api_key, get_model_name
from mcp_bridge import call_mcp_tool
from observability import TraceRecorder, configure_tracing
from tools_legacy import estimate_trip_budget, get_transport_options, get_weather_forecast
from knowledge import search_knowledge

ROOT = Path(__file__).resolve().parent


def _llm() -> LLM:
    return LLM(model=f"gemini/{get_model_name()}", api_key=get_api_key())


def _mcp_stdio(tool_filter: list[str]) -> MCPServerStdio:
    return MCPServerStdio(
        command=sys.executable,
        args=[str((ROOT / "mcp_server.py").resolve())],
        tool_filter=create_static_tool_filter(allowed_tool_names=tool_filter),
        cache_tools_list=True,
    )


@tool("check_payment")
def billing_check_payment(payment_id: str) -> str:
    """Перевірити оплату від імені billing."""
    return call_mcp_tool("billing", "check_payment", {"payment_id": payment_id})


@tool("get_booking")
def billing_get_booking(booking_id: str) -> str:
    """Перевірити бронь від імені billing."""
    return call_mcp_tool("billing", "get_booking", {"booking_id": booking_id})


@tool("estimate_trip_budget")
def billing_budget(city: str, days: int, travelers: int = 1, style: str = "standard") -> str:
    """Порахувати бюджет поїздки."""
    return str(estimate_trip_budget.invoke({"city": city, "days": days, "travelers": travelers, "style": style}))


@tool("get_weather_forecast")
def tech_weather(city: str, days: int = 1) -> str:
    """Прогноз погоди для tech-агента."""
    return str(get_weather_forecast.invoke({"city": city, "days": days}))


@tool("get_transport_options")
def tech_transport(origin: str, destination: str, travelers: int = 1) -> str:
    """Варіанти проїзду для tech-агента."""
    return str(get_transport_options.invoke({"origin": origin, "destination": destination, "travelers": travelers}))


@tool("search_knowledge")
def researcher_search(query: str) -> str:
    """Пошук у базі знань для researcher."""
    return str(search_knowledge.invoke({"query": query}))


def build_crew() -> Crew:
    configure_tracing("hw3-mas-production")
    model = _llm()
    manager = Agent(
        role="Travel Supervisor",
        goal="Визначити тип запиту і делегувати billing, tech або researcher",
        backstory="Координатор туристичної підтримки. Не змінює статус броні.",
        llm=model,
        allow_delegation=True,
        verbose=False,
    )
    billing = Agent(
        role="Billing Specialist",
        goal="Перевірити оплату, бронь і бюджет поїздки",
        backstory="Працює з PAY- і BK- номерами. Зміну статусу сам не виконує.",
        llm=model,
        allow_delegation=False,
        tools=[billing_check_payment, billing_get_booking, billing_budget],
        mcps=[_mcp_stdio(["check_payment", "get_booking", "search_faq", "estimate_cancellation"])],
        verbose=False,
    )
    tech = Agent(
        role="Tech Specialist",
        goal="Пояснити маршрут, транспорт і погоду",
        backstory="Логістика поїздки. Не має доступу до зміни статусу броні.",
        llm=model,
        allow_delegation=False,
        tools=[tech_weather, tech_transport],
        mcps=[_mcp_stdio(["search_faq", "get_booking"])],
        verbose=False,
    )
    researcher = Agent(
        role="Research Specialist",
        goal="Знайти правила, безпеку і що подивитися в місті",
        backstory="Шукає в базі знань. Не рахує оплати.",
        llm=model,
        allow_delegation=False,
        tools=[researcher_search],
        mcps=[_mcp_stdio(["search_faq"])],
        verbose=False,
    )
    task = Task(
        description=(
            "Оброби запит туриста: {query}\n"
            "1. Визнач маршрут: billing, tech або researcher.\n"
            "2. Делегуй відповідному спеціалісту.\n"
            "3. Поверни коротку відповідь українською лише на фактах tools."
        ),
        expected_output="Коротка відповідь українською.",
        agent=manager,
    )
    return Crew(
        agents=[billing, tech, researcher],
        tasks=[task],
        process=Process.hierarchical,
        manager_agent=manager,
        verbose=False,
    )


def run_crew(query: str, trace: TraceRecorder | None = None) -> dict[str, Any]:
    reset_rate_limiter()
    os.environ.setdefault("CREWAI_TRACING_ENABLED", "false")
    recorder = trace or TraceRecorder("crewai")
    ok, processed = input_guardrail(query)
    recorder.span("input_guardrail", allowed=ok, detail=processed if not ok else "ok")
    if not ok:
        return {"status": "blocked", "answer": processed, "trace": recorder, "elapsed_ms": 0}

    started = time.monotonic()
    crew = build_crew()
    result = crew.kickoff(inputs={"query": processed})
    answer = output_guardrail(str(result))
    usage = getattr(crew, "usage_metrics", None)
    tokens = {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0}
    if usage is not None:
        tokens = {
            "input_tokens": int(getattr(usage, "prompt_tokens", 0) or 0),
            "output_tokens": int(getattr(usage, "completion_tokens", 0) or 0),
            "total_tokens": int(getattr(usage, "total_tokens", 0) or 0),
        }
        recorder.add_usage(tokens)
    elapsed_ms = int((time.monotonic() - started) * 1000)
    recorder.span("crew_result", answer=answer[:400], tokens=tokens)
    return {"status": "done", "answer": answer, "trace": recorder, "tokens": tokens, "elapsed_ms": elapsed_ms}
