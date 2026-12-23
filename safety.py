"""Захисні механізми агента: max_steps, timeout і детекція зациклення."""

from __future__ import annotations

import hashlib
import json
import time
from typing import Any

# Рекомендовані значення з умови ДЗ.
MAX_STEPS = 12
TIMEOUT_SECONDS = 120
LOOP_MAX_REPEATS = 3


class TimeoutExceeded(Exception):
    """Сигнал, що загальний тайм-аут виконання вичерпано."""


class LoopDetector:
    """Детекція зациклення: той самий tool з тими самими аргументами кілька разів поспіль."""

    def __init__(self, max_repeats: int = LOOP_MAX_REPEATS) -> None:
        self.recent_calls: list[str] = []
        self.max_repeats = max_repeats

    def reset(self) -> None:
        """Очистити історію перед новим запуском агента."""
        self.recent_calls.clear()

    def _hash_call(self, tool_name: str, args: dict[str, Any]) -> str:
        """Стабільний хеш виклику: назва tool + відсортовані аргументи."""
        payload = json.dumps(
            {"tool": tool_name, "args": args},
            ensure_ascii=False,
            sort_keys=True,
            default=str,
        )
        return hashlib.md5(payload.encode("utf-8")).hexdigest()

    def check(self, tool_name: str, args: dict[str, Any] | None = None) -> bool:
        """Перевірити, чи виклик повторюється.

        Returns:
            True, якщо виявлено зациклення.
        """
        call_hash = self._hash_call(tool_name, args or {})
        self.recent_calls.append(call_hash)
        if len(self.recent_calls) >= self.max_repeats:
            last_n = self.recent_calls[-self.max_repeats :]
            if len(set(last_n)) == 1:
                return True
        return False

    def check_tool_calls(self, tool_calls: list[dict[str, Any]]) -> bool:
        """Перевірити всі tool calls поточного кроку агента."""
        for call in tool_calls:
            name = call.get("name") or "unknown"
            args = call.get("args") or {}
            if not isinstance(args, dict):
                args = {"value": args}
            if self.check(name, args):
                return True
        return False


def elapsed_seconds(started_at: float) -> float:
    """Скільки секунд минуло від старту (монотонний годинник)."""
    return time.monotonic() - started_at


def check_timeout(started_at: float, timeout_seconds: float = TIMEOUT_SECONDS) -> None:
    """Кинути TimeoutExceeded, якщо ліміт часу вичерпано."""
    if elapsed_seconds(started_at) >= timeout_seconds:
        raise TimeoutExceeded(
            f"Перевищено тайм-аут виконання ({timeout_seconds} с)."
        )


def is_max_steps_reached(step_count: int, max_steps: int = MAX_STEPS) -> bool:
    """Чи досягнуто ліміт ітерацій циклу LLM–tools–LLM."""
    return step_count >= max_steps
