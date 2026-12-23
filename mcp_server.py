"""MCP-сервер туристичної підтримки: tools, resources і prompt.

Окремі payload-функції зручно перевіряти без stdio.
Логи в stdout не пишемо: транспорт stdio ламається від зайвого друку.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import Any

from pathlib import Path

from mcp.server.fastmcp import FastMCP

STATE_PATH = Path(__file__).resolve().parent / "bookings_state.json"

mcp = FastMCP(
    name="ukraine_travel_support",
    instructions=(
        "Сервер туристичної підтримки подорожей Україною. "
        "Дає статус броні, оплату, FAQ і зміну статусу бронювання."
    ),
)

BOOKING_ID_RE = re.compile(r"^BK-\d{3,8}$", re.IGNORECASE)
PAYMENT_ID_RE = re.compile(r"^PAY-\d{3,8}$", re.IGNORECASE)
ALLOWED_STATUSES = {"confirmed", "cancelled", "refund_requested", "completed"}

# Навчальні броні. PII тримаємо тут і не віддаємо в публічній відповіді.
BOOKINGS: dict[str, dict[str, Any]] = {
    "BK-1001": {
        "city": "Львів",
        "hotel_name": "Hotel Lviv",
        "check_in": "2026-05-10",
        "nights": 2,
        "guests": 1,
        "total": 3200.0,
        "currency": "UAH",
        "status": "confirmed",
        "payment_id": "PAY-1001",
        "customer_email": "traveler@example.com",
        "customer_phone": "+380501112233",
    },
    "BK-1002": {
        "city": "Одеса",
        "hotel_name": "Black Sea Inn",
        "check_in": "2026-06-02",
        "nights": 3,
        "guests": 2,
        "total": 6900.0,
        "currency": "UAH",
        "status": "confirmed",
        "payment_id": "PAY-1002",
        "customer_email": "guest@example.com",
    },
    "BK-1003": {
        "city": "Київ",
        "hotel_name": "Podil Rooms",
        "check_in": "2026-04-18",
        "nights": 1,
        "guests": 1,
        "total": 1800.0,
        "currency": "UAH",
        "status": "completed",
        "payment_id": "PAY-1003",
    },
}

PAYMENTS: dict[str, dict[str, Any]] = {
    "PAY-1001": {
        "booking_id": "BK-1001",
        "status": "completed",
        "amount": 3200.0,
        "currency": "UAH",
        "method": "Visa *4242",
    },
    "PAY-1002": {
        "booking_id": "BK-1002",
        "status": "pending",
        "amount": 6900.0,
        "currency": "UAH",
        "method": "Mastercard *5555",
    },
    "PAY-1003": {
        "booking_id": "BK-1003",
        "status": "completed",
        "amount": 1800.0,
        "currency": "UAH",
        "method": "Visa *1111",
    },
}

FAQ_DB: dict[str, str] = {
    "payment": "Оплату броні можна перевірити за номером PAY-XXXX. Статуси: pending, completed, refunded.",
    "booking": "Бронь має номер BK-XXXX. Скасування або зміна статусу потребує підтвердження оператора.",
    "cancel": "Безкоштовне скасування діє до 48 годин до заїзду. Пізніше можливе утримання вартості першої ночі.",
    "transport": "Між обласними центрами зручно їхати потягом Укрзалізниці. Квитки краще брати за кілька днів.",
    "safety": "Під час повітряної тривоги йдіть в укриття. Не фотографуйте блокпости і військову техніку.",
    "documents": "Для внутрішньої поїздки достатньо паспорта або ID-картки. Копії документів тримайте окремо.",
}

# Журнал ризикових змін статусу — потрібен тестам і HITL-демо.
STATUS_LOG: list[dict[str, Any]] = []

_DEFAULT_BOOKINGS = {key: dict(value) for key, value in BOOKINGS.items()}


def _load_state() -> None:
    """Підхопити статуси броней після рестарту MCP-процесу."""
    if not STATE_PATH.exists():
        return
    try:
        saved = json.loads(STATE_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return
    for booking_id, payload in (saved.get("bookings") or {}).items():
        if booking_id in BOOKINGS and isinstance(payload, dict):
            BOOKINGS[booking_id].update(payload)
    STATUS_LOG.clear()
    STATUS_LOG.extend(saved.get("status_log") or [])


def _save_state() -> None:
    """Записати статуси на диск, бо кожен stdio-виклик піднімає новий процес."""
    STATE_PATH.write_text(
        json.dumps({"bookings": BOOKINGS, "status_log": STATUS_LOG}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def reset_status_log() -> None:
    """Очистити журнал змін статусу перед сценарієм."""
    STATUS_LOG.clear()


def reset_bookings() -> None:
    """Повернути навчальні броні до початкових статусів."""
    BOOKINGS.clear()
    BOOKINGS.update({key: dict(value) for key, value in _DEFAULT_BOOKINGS.items()})
    STATUS_LOG.clear()
    if STATE_PATH.exists():
        STATE_PATH.unlink()


_load_state()


def _normalize_booking_id(booking_id: str) -> str:
    return booking_id.strip().upper()


def _normalize_payment_id(payment_id: str) -> str:
    return payment_id.strip().upper()


def _public_booking(booking_id: str, booking: dict[str, Any]) -> dict[str, Any]:
    """Прибрати email і телефон перед видачею даних броні."""
    hidden = {"customer_email", "customer_phone"}
    safe = {key: value for key, value in booking.items() if key not in hidden}
    return {"booking_id": booking_id, **safe}


def get_booking_payload(booking_id: str) -> dict[str, Any]:
    """Повернути безпечний статус броні або помилку валідації."""
    if not booking_id or not str(booking_id).strip():
        return {"error": "booking_id порожній."}
    normalized = _normalize_booking_id(str(booking_id))
    if not BOOKING_ID_RE.match(normalized):
        return {"error": "booking_id має бути у форматі BK-XXXX."}
    booking = BOOKINGS.get(normalized)
    if not booking:
        return {"error": f"Бронювання {normalized} не знайдено."}
    return _public_booking(normalized, booking)


def check_payment_payload(payment_id: str) -> dict[str, Any]:
    """Повернути статус оплати або помилку валідації."""
    if not payment_id or not str(payment_id).strip():
        return {"error": "payment_id порожній."}
    normalized = _normalize_payment_id(str(payment_id))
    if not PAYMENT_ID_RE.match(normalized):
        return {"error": "payment_id має бути у форматі PAY-XXXX."}
    payment = PAYMENTS.get(normalized)
    if not payment:
        return {"error": f"Оплату {normalized} не знайдено."}
    return {"payment_id": normalized, **payment}


def update_booking_status_payload(
    booking_id: str,
    new_status: str,
    reason: str,
) -> dict[str, Any]:
    """Змінити статус броні. Ризикова дія: викликати лише після HITL."""
    booking_info = get_booking_payload(booking_id)
    if "error" in booking_info:
        return booking_info

    status = (new_status or "").strip().lower()
    if status not in ALLOWED_STATUSES:
        allowed = ", ".join(sorted(ALLOWED_STATUSES))
        return {"error": f"Статус має бути одним із: {allowed}."}

    if not reason or len(reason.strip()) < 5:
        return {"error": "Причина зміни статусу має містити щонайменше 5 символів."}

    normalized = booking_info["booking_id"]
    current = BOOKINGS[normalized]["status"]
    if current == "completed" and status == "cancelled":
        return {"error": "Завершену бронь не можна скасувати."}
    if current == status:
        return {"error": f"Бронь {normalized} уже має статус {status}."}

    BOOKINGS[normalized]["status"] = status
    record = {
        "booking_id": normalized,
        "old_status": current,
        "new_status": status,
        "reason": reason.strip(),
        "updated_at": datetime.now(tz=timezone.utc).isoformat(),
    }
    STATUS_LOG.append(record)
    _save_state()
    return {"ok": True, **record, "booking": _public_booking(normalized, BOOKINGS[normalized])}


def search_faq_payload(query: str) -> list[dict[str, str]]:
    """Знайти FAQ за ключем або значущими словами відповіді."""
    if not query or len(query.strip()) < 3:
        return [{"topic": "error", "answer": "FAQ-запит має містити мінімум 3 символи."}]
    query_lower = query.lower().strip()
    results: list[dict[str, str]] = []
    for key, value in FAQ_DB.items():
        words = [word for word in query_lower.split() if len(word) > 3]
        if query_lower in key or key in query_lower or any(word in value.lower() for word in words):
            results.append({"topic": key, "answer": value})
    if not results:
        return [{"topic": "no_results", "answer": f'FAQ для запиту "{query}" не знайдено.'}]
    return results


def estimate_cancellation_payload(booking_id: str) -> dict[str, Any]:
    """Оцінити наслідок скасування без зміни статусу."""
    booking = get_booking_payload(booking_id)
    if "error" in booking:
        return booking
    fee = round(float(booking["total"]) / max(int(booking["nights"]), 1), 2)
    return {
        "booking_id": booking["booking_id"],
        "status": booking["status"],
        "free_cancel_hours": 48,
        "late_cancel_fee_uah": fee,
        "note": "Саме скасування виконує update_booking_status після підтвердження людини.",
    }


@mcp.tool()
def get_booking(booking_id: str) -> str:
    """Перевірити туристичну бронь за ID у форматі BK-XXXX.

    Викликайте, коли клієнт питає статус готелю, дати заїзду, місто
    або суму бронювання. Не змінює дані. Не використовуйте для оплати
    чи скасування.

    Args:
        booking_id: Номер броні, наприклад BK-1001.

    Returns:
        JSON зі статусом броні без email і телефону клієнта.
    """
    try:
        return json.dumps(get_booking_payload(booking_id), ensure_ascii=False, indent=2)
    except Exception as exc:  # noqa: BLE001 — tool має повернути текст помилки, а не впасти
        return json.dumps({"error": f"Не вдалося прочитати бронь: {exc}"}, ensure_ascii=False)


@mcp.tool()
def check_payment(payment_id: str) -> str:
    """Перевірити оплату туристичної броні за ID у форматі PAY-XXXX.

    Викликайте, коли питають, чи пройшла оплата, яка сума або метод.
    Не змінює платіж і не робить повернення.

    Args:
        payment_id: Номер оплати, наприклад PAY-1001.

    Returns:
        JSON зі статусом, сумою і валютою.
    """
    try:
        return json.dumps(check_payment_payload(payment_id), ensure_ascii=False, indent=2)
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": f"Не вдалося перевірити оплату: {exc}"}, ensure_ascii=False)


@mcp.tool()
def update_booking_status(booking_id: str, new_status: str, reason: str) -> str:
    """Змінити статус броні. РИЗИКОВА ДІЯ: потрібне підтвердження людини.

    Викликайте лише коли клієнт явно просить скасувати бронь, підтвердити
    її або позначити повернення. Допустимі статуси: confirmed, cancelled,
    refund_requested, completed. Перед фактичним викликом MAS має зупинитися
    через HITL. Не використовуйте для перегляду броні чи FAQ.

    Args:
        booking_id: Номер броні BK-XXXX.
        new_status: Новий статус зі списку дозволених.
        reason: Причина зміни, мінімум 5 символів.

    Returns:
        JSON із попереднім і новим статусом або текст помилки.
    """
    try:
        payload = update_booking_status_payload(booking_id, new_status, reason)
        return json.dumps(payload, ensure_ascii=False, indent=2)
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": f"Не вдалося змінити статус: {exc}"}, ensure_ascii=False)


@mcp.tool()
def search_faq(query: str) -> str:
    """Знайти відповідь у FAQ туристичної підтримки.

    Викликайте для правил оплати, скасування, транспорту, документів
    і безпеки. Не використовуйте для точного статусу конкретної броні.

    Args:
        query: Пошуковий запит українською або англійською, мінімум 3 символи.

    Returns:
        JSON-список тем і відповідей.
    """
    try:
        return json.dumps(search_faq_payload(query), ensure_ascii=False, indent=2)
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": f"Не вдалося знайти FAQ: {exc}"}, ensure_ascii=False)


@mcp.tool()
def estimate_cancellation(booking_id: str) -> str:
    """Оцінити умови скасування броні без зміни статусу.

    Викликайте, коли клієнт питає, чи можна скасувати BK-XXXX і який
    може бути штраф. Саме скасування цим tool не виконується.

    Args:
        booking_id: Номер броні BK-XXXX.

    Returns:
        JSON з правилом 48 годин і орієнтовним штрафом.
    """
    try:
        return json.dumps(estimate_cancellation_payload(booking_id), ensure_ascii=False, indent=2)
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": f"Не вдалося оцінити скасування: {exc}"}, ensure_ascii=False)


@mcp.resource("faq://general")
def faq_general() -> str:
    """Read-only довідник: загальні правила туристичної підтримки."""
    lines = ["FAQ туристичної підтримки Ukraine Travel:"]
    for topic, answer in FAQ_DB.items():
        lines.append(f"- {topic}: {answer}")
    return "\n".join(lines)


@mcp.resource("booking://{booking_id}")
def booking_resource(booking_id: str) -> str:
    """Read-only картка броні за URI booking://BK-XXXX."""
    return json.dumps(get_booking_payload(booking_id), ensure_ascii=False, indent=2)


@mcp.prompt()
def travel_reply(name: str, issue: str, tone: str = "ввічливий") -> str:
    """Шаблон відповіді клієнту туристичної підтримки.

    Args:
        name: Ім'я клієнта.
        issue: Короткий опис питання або проблеми.
        tone: Тон відповіді, наприклад ввічливий або офіційний.
    """
    return (
        f"Підготуй {tone} відповідь українською для клієнта {name}.\n"
        f"Питання клієнта: {issue}.\n"
        "Спирайся лише на факти з tools і FAQ. Не розкривай email, телефон "
        "і платіжні реквізити. Якщо дія змінює статус броні, прямо напиши, "
        "що її має підтвердити оператор."
    )


if __name__ == "__main__":
    mcp.run(transport="stdio")
