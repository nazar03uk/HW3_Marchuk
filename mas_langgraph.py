"""MAS туристичної підтримки: supervisor + billing / tech / researcher / general.

Імена агентів узяті з RouteDecision умови ДЗ3. Домен лишився туристичним,
як у ДЗ1 і ДЗ2: billing рахує оплату і бюджет, tech закриває логістику,
researcher шукає в ChromaDB.
"""

from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from typing import Annotated, Any, Literal, TypedDict

from langchain_core.messages import AIMessage, HumanMessage
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from pydantic import BaseModel, Field

from guardrails import input_guardrail, output_guardrail, rate_limit_guardrail, reset_rate_limiter, tool_guardrail
from hitl import approval_node
from knowledge import search_knowledge
from llm import get_llm, message_text, usage_from_response
from mcp_bridge import MCP_TOOL_NAMES, call_mcp_tool
from observability import TraceRecorder, configure_tracing
from plan_execute import draft_answer, invoke_with_retry, local_budget, make_plan, replan
from safety import MAX_STEPS, TIMEOUT_SECONDS, LoopDetector, TimeoutExceeded, check_timeout, is_max_steps_reached
from tools_legacy import estimate_trip_budget, find_attractions, get_transport_options, get_weather_forecast
from trajectory_logger import TrajectoryLogger

ROOT = Path(__file__).resolve().parent
DEFAULT_DB_PATH = ROOT / "agent_state.db"
TRAJECTORY_PATH = ROOT / "trajectory.json"

LOGGER = TrajectoryLogger()
LOOP_DETECTOR = LoopDetector()

LOCAL_TOOLS = {
    "get_weather_forecast": get_weather_forecast,
    "find_attractions": find_attractions,
    "estimate_trip_budget": estimate_trip_budget,
    "get_transport_options": get_transport_options,
    "search_knowledge": search_knowledge,
}


class RouteDecision(BaseModel):
    """Рішення supervisor, куди віддати запит."""

    action: Literal["billing", "tech", "researcher", "general"] = Field(
        description="Категорія запиту: billing, tech, researcher або general"
    )
    reasoning: str = Field(description="Коротке пояснення маршруту українською")


class StepAction(BaseModel):
    """Один крок агента: викликати tool або завершити відповідь."""

    done: bool = Field(description="True, якщо можна відповідати без нового tool")
    tool: str | None = Field(default=None, description="Назва tool, якщо done=False")
    args: dict[str, Any] = Field(default_factory=dict, description="Аргументи tool")
    answer: str | None = Field(default=None, description="Чернетка відповіді, якщо done=True")


class MASState(TypedDict):
    """Стан supervisor-графа."""

    messages: Annotated[list, add_messages]
    current_agent: str
    plan: list[str]
    current_step: int
    results: list[str]
    step_count: int
    trajectory: list[dict[str, Any]]
    completed: bool
    user_query: str
    session_id: str
    blocked: bool
    final_answer: str
    pending_action: dict[str, Any] | None
    awaiting_approval: bool
    hitl_approved: bool
    started_at: float
    stop_reason: str
    route_reasoning: str


def initial_state(query: str, session_id: str = "demo") -> MASState:
    """Початковий стан нового запиту."""
    return {
        "messages": [HumanMessage(content=query)],
        "current_agent": "",
        "plan": [],
        "current_step": 0,
        "results": [],
        "step_count": 0,
        "trajectory": [],
        "completed": False,
        "user_query": query,
        "session_id": session_id,
        "blocked": False,
        "final_answer": "",
        "pending_action": None,
        "awaiting_approval": False,
        "hitl_approved": False,
        "started_at": time.monotonic(),
        "stop_reason": "completed",
        "route_reasoning": "",
    }


def thread_config(thread_id: str) -> dict[str, Any]:
    return {"configurable": {"thread_id": thread_id}}


def open_sqlite_saver(db_path: str | Path = DEFAULT_DB_PATH) -> tuple[sqlite3.Connection, SqliteSaver]:
    """Файловий SqliteSaver, щоб стан переживав рестарт і HITL."""
    path = Path(db_path)
    conn = sqlite3.connect(str(path), check_same_thread=False)
    saver = SqliteSaver(conn)
    saver.setup()
    return conn, saver


def _log(agent_name: str, node_name: str, step: int, input_data: Any, output_data: Any, tools: list | None = None, started: float | None = None) -> dict[str, Any]:
    duration = int((time.monotonic() - started) * 1000) if started else 0
    LOGGER.log_step(
        step_number=step,
        node_name=node_name,
        input_data=input_data,
        output_data=output_data,
        tool_calls=tools or [],
        duration_ms=duration,
        agent_name=agent_name,
    )
    return LOGGER.steps[-1]


def dispatch_tool(agent_name: str, tool_name: str, args: dict[str, Any], trace: TraceRecorder | None = None) -> str:
    """Викликати локальний Pydantic-tool або MCP після allowlist."""
    allowed, message = tool_guardrail(agent_name, tool_name, args or {})
    if not allowed:
        if trace:
            trace.span("tool_guardrail", agent=agent_name, tool=tool_name, allowed=False, detail=message)
        return message
    if tool_name in MCP_TOOL_NAMES:
        return call_mcp_tool(agent_name, tool_name, args or {}, trace)
    tool_fn = LOCAL_TOOLS.get(tool_name)
    if tool_fn is None:
        return f"Невідомий tool: {tool_name}"
    try:
        result = tool_fn.invoke(args or {})
    except Exception as exc:  # noqa: BLE001 — ValidationError має повернутися агенту
        result = f"Помилка валідації {tool_name}: {exc}"
    if trace:
        trace.span("local_tool", agent=agent_name, tool=tool_name, args=args, result=str(result)[:400])
    return str(result)


def _choose_action(prompt: str) -> StepAction:
    llm = get_llm().with_structured_output(StepAction)
    action = invoke_with_retry(llm, prompt)
    if isinstance(action, StepAction):
        return action
    return StepAction.model_validate(action)


def _run_react(
    agent_name: str,
    query: str,
    tool_help: str,
    state: MASState,
    trace: TraceRecorder | None,
) -> dict[str, Any]:
    """Короткий ReAct-цикл з max_steps, timeout і LoopDetector."""
    results = list(state.get("results") or [])
    step_count = int(state.get("step_count") or 0)
    started_at = float(state.get("started_at") or time.monotonic())
    trajectory = list(state.get("trajectory") or [])
    LOOP_DETECTOR.reset()

    for _ in range(MAX_STEPS):
        started = time.monotonic()
        try:
            check_timeout(started_at, TIMEOUT_SECONDS)
        except TimeoutExceeded as exc:
            text = f"{exc} Часткова відповідь після {step_count} кроків."
            trajectory.append(_log(agent_name, agent_name, step_count + 1, query, text, started=started))
            return {
                "results": [*results, text],
                "final_answer": text,
                "step_count": step_count,
                "stop_reason": "timeout",
                "trajectory": trajectory,
                "completed": True,
            }
        if is_max_steps_reached(step_count, MAX_STEPS):
            text = f"Досягнуто ліміт кроків ({MAX_STEPS})."
            trajectory.append(_log(agent_name, agent_name, step_count + 1, query, text, started=started))
            return {
                "results": [*results, text],
                "final_answer": text,
                "step_count": step_count,
                "stop_reason": "max_steps",
                "trajectory": trajectory,
                "completed": True,
            }

        prompt = (
            f"Ти {agent_name}-агент туристичної підтримки. Відповідай українською.\n"
            f"Запит: {query}\n"
            f"Уже зібрані факти: {results}\n"
            f"Доступні tools:\n{tool_help}\n"
            "Якщо фактів мало — постав done=false і виклич один потрібний tool.\n"
            "Якщо можна відповісти — done=true і напиши answer. Не вигадуй ціни й статуси."
        )
        action = _choose_action(prompt)
        if trace:
            trace.span("react_step", agent=agent_name, done=action.done, tool=action.tool)

        if action.done or not action.tool:
            answer = action.answer or draft_fallback(query, results)
            trajectory.append(_log(agent_name, agent_name, step_count + 1, query, answer, started=started))
            return {
                "results": results,
                "final_answer": answer,
                "step_count": step_count + 1,
                "stop_reason": "completed",
                "trajectory": trajectory,
                "completed": True,
                "current_agent": agent_name,
            }

        call = {"name": action.tool, "args": action.args or {}}
        if LOOP_DETECTOR.check_tool_calls([call]):
            text = "Виявлено зациклення tool calls. Повертаю часткову відповідь."
            trajectory.append(_log(agent_name, agent_name, step_count + 1, call, text, [call], started))
            return {
                "results": [*results, text],
                "final_answer": text,
                "step_count": step_count + 1,
                "stop_reason": "loop_detected",
                "trajectory": trajectory,
                "completed": True,
            }

        observation = dispatch_tool(agent_name, action.tool, action.args or {}, trace)
        results.append(f"{action.tool}: {observation}")
        step_count += 1
        trajectory.append(_log(agent_name, "tools", step_count, call, observation, [call], started))

    answer = draft_fallback(query, results)
    return {
        "results": results,
        "final_answer": answer,
        "step_count": step_count,
        "stop_reason": "max_steps",
        "trajectory": trajectory,
        "completed": True,
        "current_agent": agent_name,
    }


def draft_fallback(query: str, results: list[str]) -> str:
    if results:
        return "Зібрані факти:\n" + "\n".join(results)
    return f"Не вдалося зібрати дані для запиту: {query}"


def build_graph(trace: TraceRecorder | None = None):
    """Зібрати supervisor-граф."""
    configure_tracing()
    llm = get_llm()
    router = llm.with_structured_output(RouteDecision)

    def input_node(state: MASState) -> dict[str, Any]:
        started = time.monotonic()
        query = state.get("user_query") or ""
        session_id = state.get("session_id") or "demo"
        ok_rate, rate_msg = rate_limit_guardrail(session_id)
        ok_input, processed = input_guardrail(query)
        if trace:
            trace.span("input_guardrail", allowed=ok_input and ok_rate, detail=processed if not ok_input else rate_msg)
        if not ok_rate:
            step = _log("guardrail", "input_guard", 1, query, rate_msg, started=started)
            return {"blocked": True, "completed": True, "final_answer": rate_msg, "trajectory": [step], "messages": [AIMessage(content=rate_msg)]}
        if not ok_input:
            step = _log("guardrail", "input_guard", 1, query, processed, started=started)
            return {"blocked": True, "completed": True, "final_answer": processed, "trajectory": [step], "messages": [AIMessage(content=processed)]}
        step = _log("guardrail", "input_guard", 1, query, "ok", started=started)
        return {"blocked": False, "user_query": processed, "trajectory": [step], "step_count": 1}

    def supervisor_node(state: MASState) -> dict[str, Any]:
        started = time.monotonic()
        query = state["user_query"]
        prompt = (
            "Ти supervisor туристичної підтримки подорожей Україною.\n"
            "Обери ОДНОГО агента і коротко поясни чому.\n"
            "billing — оплата, бюджет, рахунок, бронь, скасування, PAY-/BK-.\n"
            "tech — погода, транспорт, маршрут, затримка рейсу, технічні збої квитка.\n"
            "researcher — правила, безпека, документи, гіди міст, що подивитися, база знань.\n"
            "general — привітання або питання без фактів.\n"
            "Приклади:\n"
            "- 'Перевір оплату PAY-1001 і бюджет Львова' → billing\n"
            "- 'Як дістатися з Києва до Львова і яка погода?' → tech\n"
            "- 'Які правила безпеки і що подивитися у Львові?' → researcher\n"
            "- 'Привіт, чим можете допомогти?' → general\n"
            f"Запит: {query}"
        )
        decision = invoke_with_retry(router, prompt)
        if not isinstance(decision, RouteDecision):
            decision = RouteDecision.model_validate(decision)
        if trace:
            usage = {}
            trace.span("supervisor", action=decision.action, reasoning=decision.reasoning)
        step_no = int(state.get("step_count") or 0) + 1
        step = _log("supervisor", "supervisor", step_no, query, decision.model_dump(), started=started)
        trajectory = list(state.get("trajectory") or [])
        trajectory.append(step)
        return {
            "current_agent": decision.action,
            "route_reasoning": decision.reasoning,
            "step_count": step_no,
            "trajectory": trajectory,
            "messages": [AIMessage(content=f"[supervisor] {decision.action}: {decision.reasoning}")],
        }

    def billing_node(state: MASState) -> dict[str, Any]:
        """Plan-and-Execute контур billing-агента."""
        started = time.monotonic()
        query = state["user_query"]
        trajectory = list(state.get("trajectory") or [])
        plan_obj = make_plan(query)
        plan = list(plan_obj.steps)
        results: list[str] = []
        step_count = int(state.get("step_count") or 0)
        trajectory.append(_log("billing", "planner", step_count + 1, query, {"goal": plan_obj.goal, "plan": plan}, started=started))
        step_count += 1
        current = 0
        started_at = float(state.get("started_at") or time.monotonic())

        while current < len(plan) and current < MAX_STEPS:
            try:
                check_timeout(started_at, TIMEOUT_SECONDS)
            except TimeoutExceeded as exc:
                results.append(str(exc))
                break
            current_step_text = plan[current]
            action = _choose_action(
                "Ти виконавець одного кроку billing-плану.\n"
                f"Запит: {query}\n"
                f"Крок {current + 1}/{len(plan)}: {current_step_text}\n"
                f"Попередні результати: {results}\n"
                "Доступні tools: estimate_trip_budget, check_payment, get_booking, "
                "estimate_cancellation, search_faq, update_booking_status.\n"
                "Параметри бери лише з запиту. Якщо крок уже закритий фактами, done=true.\n"
                "Ризиковий update_booking_status став лише якщо клієнт явно просить змінити бронь."
            )
            if action.tool == "update_booking_status":
                pending = {"name": action.tool, "args": action.args or {}}
                trajectory.append(_log("billing", "executor", step_count + 1, current_step_text, pending, [pending], started=time.monotonic()))
                return {
                    "plan": plan,
                    "current_step": current,
                    "results": results,
                    "step_count": step_count + 1,
                    "trajectory": trajectory,
                    "pending_action": pending,
                    "awaiting_approval": True,
                    "current_agent": "billing",
                    "messages": [AIMessage(content=f"[billing] очікує HITL: {pending}")],
                }
            if action.done or not action.tool:
                observation = action.answer or "Крок закрито без tool."
            elif action.tool == "estimate_trip_budget":
                allowed, msg = tool_guardrail("billing", "estimate_trip_budget", action.args or {})
                observation = local_budget(action.args or {}) if allowed else msg
            else:
                observation = dispatch_tool("billing", action.tool, action.args or {}, trace)
            results.append(f"Крок {current + 1}: {observation}")
            step_count += 1
            trajectory.append(
                _log("billing", "executor", step_count, current_step_text, observation, [{"name": action.tool, "args": action.args}], started=time.monotonic())
            )
            current += 1
            decision = replan(plan_obj.goal, plan, current, results)
            trajectory.append(_log("billing", "replanner", step_count + 1, results, decision.model_dump(), started=time.monotonic()))
            step_count += 1
            if decision.action == "finish":
                break
            if decision.action == "replan" and decision.updated_steps:
                plan = [step.strip() for step in decision.updated_steps if str(step).strip()] or plan
                current = 0

        answer = draft_answer(query, results)
        if trace:
            trace.span("billing_done", steps=len(results))
        return {
            "plan": plan,
            "current_step": current,
            "results": results,
            "step_count": step_count,
            "trajectory": trajectory,
            "final_answer": answer,
            "completed": True,
            "awaiting_approval": False,
            "current_agent": "billing",
            "messages": [AIMessage(content=f"[billing] {answer}")],
        }

    def tech_node(state: MASState) -> dict[str, Any]:
        result = _run_react(
            "tech",
            state["user_query"],
            "- get_weather_forecast — погода;\n- get_transport_options — маршрут;\n- get_booking — статус броні;\n- search_faq — правила транспорту.",
            state,
            trace,
        )
        result["messages"] = [AIMessage(content=f"[tech] {result.get('final_answer', '')}")]
        return result

    def researcher_node(state: MASState) -> dict[str, Any]:
        result = _run_react(
            "researcher",
            state["user_query"],
            "- search_knowledge — база знань ChromaDB;\n- find_attractions — пам'ятки;\n- search_faq — короткі правила.",
            state,
            trace,
        )
        result["messages"] = [AIMessage(content=f"[researcher] {result.get('final_answer', '')}")]
        return result

    def general_node(state: MASState) -> dict[str, Any]:
        # Короткий ReAct: FAQ і find_attractions з ДЗ1, без ризикових дій.
        result = _run_react(
            "general",
            state["user_query"],
            "- search_faq — короткі правила підтримки;\n- find_attractions — що подивитися в місті, якщо його названо.",
            state,
            trace,
        )
        result["messages"] = [AIMessage(content=f"[general] {result.get('final_answer', '')}")]
        return result

    def finalize_node(state: MASState) -> dict[str, Any]:
        started = time.monotonic()
        safe = output_guardrail(state.get("final_answer") or "")
        if trace:
            trace.span("output_guardrail", chars=len(safe))
        trajectory = list(state.get("trajectory") or [])
        trajectory.append(_log(state.get("current_agent") or "finalize", "finalize", int(state.get("step_count") or 0) + 1, state.get("final_answer"), safe, started=started))
        LOGGER.save(TRAJECTORY_PATH)
        return {
            "final_answer": safe,
            "completed": True,
            "trajectory": trajectory,
            "messages": [AIMessage(content=safe)],
        }

    def route_after_input(state: MASState) -> Literal["supervisor", "finalize"]:
        return "finalize" if state.get("blocked") else "supervisor"

    def route_after_supervisor(state: MASState) -> Literal["billing", "tech", "researcher", "general"]:
        agent = state.get("current_agent") or "general"
        if agent in {"billing", "tech", "researcher", "general"}:
            return agent  # type: ignore[return-value]
        return "general"

    def route_after_billing(state: MASState) -> Literal["approval", "finalize"]:
        return "approval" if state.get("awaiting_approval") else "finalize"

    graph = StateGraph(MASState)
    graph.add_node("input_guard", input_node)
    graph.add_node("supervisor", supervisor_node)
    graph.add_node("billing", billing_node)
    graph.add_node("tech", tech_node)
    graph.add_node("researcher", researcher_node)
    graph.add_node("general", general_node)
    graph.add_node("approval", approval_node)
    graph.add_node("finalize", finalize_node)

    graph.add_edge(START, "input_guard")
    graph.add_conditional_edges("input_guard", route_after_input)
    graph.add_conditional_edges("supervisor", route_after_supervisor)
    graph.add_conditional_edges("billing", route_after_billing)
    graph.add_edge("approval", "finalize")
    graph.add_edge("tech", "finalize")
    graph.add_edge("researcher", "finalize")
    graph.add_edge("general", "finalize")
    graph.add_edge("finalize", END)
    return graph


def compile_mas(trace: TraceRecorder | None = None, db_path: str | Path = DEFAULT_DB_PATH):
    """Скомпілювати граф із SqliteSaver. Повертає app і connection."""
    conn, saver = open_sqlite_saver(db_path)
    app = build_graph(trace).compile(checkpointer=saver)
    return app, conn


def run_mas(
    query: str,
    *,
    thread_id: str = "mas-demo",
    session_id: str | None = None,
    resume: Any = None,
    trace: TraceRecorder | None = None,
    db_path: str | Path = DEFAULT_DB_PATH,
) -> dict[str, Any]:
    """Запустити MAS. Якщо граф зупинився на HITL і resume не передано — повернути waiting."""
    LOGGER.reset(query=query)
    LOOP_DETECTOR.reset()
    recorder = trace or TraceRecorder("langgraph-mas")
    app, conn = compile_mas(recorder, db_path=db_path)
    config = thread_config(thread_id)
    try:
        if resume is not None:
            from langgraph.types import Command

            result = app.invoke(Command(resume=resume), config=config)
        else:
            result = app.invoke(initial_state(query, session_id=session_id or thread_id), config=config)
        snapshot = app.get_state(config)
        interrupted = bool(snapshot.tasks and any(getattr(task, "interrupts", None) for task in snapshot.tasks))
        if not interrupted and isinstance(result, dict) and result.get("__interrupt__"):
            interrupted = True
        payload = None
        if interrupted:
            if snapshot.tasks and getattr(snapshot.tasks[0], "interrupts", None):
                payload = snapshot.tasks[0].interrupts[0].value
            recorder.span("hitl_pause", waiting=True)
            return {
                "status": "waiting_hitl",
                "answer": "",
                "interrupt": payload,
                "state": snapshot.values,
                "trace": recorder,
                "trajectory": LOGGER.to_dict(),
            }
        answer = ""
        if isinstance(result, dict):
            answer = result.get("final_answer") or ""
        recorder.span("final", answer=answer[:400], agent=(result or {}).get("current_agent") if isinstance(result, dict) else "")
        return {
            "status": "done",
            "answer": answer,
            "state": result,
            "trace": recorder,
            "trajectory": LOGGER.to_dict(),
            "agent": (result or {}).get("current_agent") if isinstance(result, dict) else "",
        }
    finally:
        conn.close()


if __name__ == "__main__":
    demo_queries = [
        "Перевір оплату PAY-1001 і порахуй стандартний бюджет на 3 дні у Львові для двох.",
        "Як дістатися з Києва до Львова і яка там погода на 2 дні?",
        "Які правила безпеки та документи потрібні для подорожі Україною? Що подивитися у Львові?",
    ]
    for index, query in enumerate(demo_queries, start=1):
        print("=" * 72)
        print(query)
        outcome = run_mas(query, thread_id=f"demo-{index}")
        print(outcome["status"], outcome.get("agent"))
        print(outcome.get("answer"))
