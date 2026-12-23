"""Persistence: запустити MAS, перервати після supervisor і відновити з SqliteSaver."""

from __future__ import annotations

import json
import sys
from pathlib import Path

from mas_langgraph import DEFAULT_DB_PATH, LOGGER, initial_state, thread_config

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

OUTPUT = Path(__file__).resolve().parent / "outputs" / "persistence.json"
THREAD = "persist-mas-001"
QUERY = "Як дістатися з Києва до Одеси і яка там погода?"


def main() -> None:
    LOGGER.reset(query=QUERY)
    conn, saver = __import__("mas_langgraph").open_sqlite_saver(DEFAULT_DB_PATH)
    from mas_langgraph import build_graph

    app = build_graph().compile(checkpointer=saver)
    config = thread_config(THREAD)

    stopped = None
    for event in app.stream(initial_state(QUERY, session_id=THREAD), config=config, stream_mode="values"):
        stopped = event
        # Зупиняємось після supervisor, поки агент ще не відповів.
        if event.get("current_agent") and not event.get("completed"):
            break

    snapshot = app.get_state(config)
    stopped_report = {
        "phase": "stopped_after_supervisor",
        "thread_id": THREAD,
        "current_agent": snapshot.values.get("current_agent"),
        "completed": snapshot.values.get("completed"),
        "next": list(snapshot.next),
        "route_reasoning": snapshot.values.get("route_reasoning"),
    }
    print("Після зупинки:")
    print(json.dumps(stopped_report, ensure_ascii=False, indent=2))
    conn.close()

    conn2, saver2 = __import__("mas_langgraph").open_sqlite_saver(DEFAULT_DB_PATH)
    app2 = build_graph().compile(checkpointer=saver2)
    restored = app2.get_state(config)
    print("\nВідновлений стан:")
    print(
        json.dumps(
            {
                "current_agent": restored.values.get("current_agent"),
                "completed": restored.values.get("completed"),
                "next": list(restored.next),
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    continued = app2.invoke(None, config=config)
    report = {
        "stopped": stopped_report,
        "restored_agent": restored.values.get("current_agent"),
        "continued_completed": continued.get("completed"),
        "continued_agent": continued.get("current_agent"),
        "answer": continued.get("final_answer"),
        "db_exists": DEFAULT_DB_PATH.exists(),
    }
    print("\nПісля відновлення:")
    print(json.dumps({k: report[k] for k in report if k != "answer"}, ensure_ascii=False, indent=2))
    print(report["answer"])
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Збережено: {OUTPUT}")
    conn2.close()


if __name__ == "__main__":
    main()
