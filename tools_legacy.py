"""Інструменти туристичного планувальника з Pydantic v2 валідацією.

Кожен tool має:
- BaseModel для параметрів;
- Field(description=...) — LLM читає опис під час вибору інструмента;
- field_validator — відхиляє некоректні входи зрозумілим повідомленням;
- docstring — пояснює, КОЛИ викликати інструмент.
"""

from __future__ import annotations

from typing import Literal

from langchain_core.tools import tool
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

# Підтримувані міста (канонічні назви українською).
SUPPORTED_CITIES = (
    "Київ",
    "Львів",
    "Одеса",
    "Харків",
    "Дніпро",
    "Чернівці",
    "Ужгород",
    "Івано-Франківськ",
    "Кам'янець-Подільський",
    "Луцьк",
)

# Нормалізація синонімів і латинських назв до канонічної форми.
CITY_ALIASES: dict[str, str] = {
    "київ": "Київ",
    "киев": "Київ",
    "kyiv": "Київ",
    "kiev": "Київ",
    "львів": "Львів",
    "львов": "Львів",
    "lviv": "Львів",
    "lvov": "Львів",
    "одеса": "Одеса",
    "одесса": "Одеса",
    "odesa": "Одеса",
    "odessa": "Одеса",
    "харків": "Харків",
    "харьков": "Харків",
    "kharkiv": "Харків",
    "kharkov": "Харків",
    "дніпро": "Дніпро",
    "днепр": "Дніпро",
    "dnipro": "Дніпро",
    "dnipro city": "Дніпро",
    "чернівці": "Чернівці",
    "черновцы": "Чернівці",
    "chernivtsi": "Чернівці",
    "ужгород": "Ужгород",
    "uzhhorod": "Ужгород",
    "uzhgorod": "Ужгород",
    "івано-франківськ": "Івано-Франківськ",
    "ивано-франковск": "Івано-Франківськ",
    "ivano-frankivsk": "Івано-Франківськ",
    "ivano frankivsk": "Івано-Франківськ",
    "кам'янець-подільський": "Кам'янець-Подільський",
    "камянець-подільський": "Кам'янець-Подільський",
    "kamianets-podilskyi": "Кам'янець-Подільський",
    "луцьк": "Луцьк",
    "луцк": "Луцьк",
    "lutsk": "Луцьк",
}

ATTRACTION_CATEGORIES = ("history", "nature", "food", "museum", "all")
BUDGET_STYLES = ("economy", "standard", "comfort")


def normalize_city(value: str) -> str:
    """Повертає канонічну назву міста або кидає ValueError."""
    key = value.strip().lower().replace("’", "'")
    if key in CITY_ALIASES:
        return CITY_ALIASES[key]
    supported = ", ".join(SUPPORTED_CITIES)
    raise ValueError(
        f"Місто '{value}' не підтримується. Доступні міста: {supported}."
    )


def _validate_city_field(value: str) -> str:
    """Спільна перевірка назви міста для всіх схем."""
    if not value or len(value.strip()) < 2:
        raise ValueError("Назва міста повинна містити мінімум 2 символи")
    return normalize_city(value)


# ── Mock-дані (у навчальному ДЗ без зовнішніх API) ───────────────────────────

WEATHER_DATA: dict[str, dict] = {
    "Київ": {"temp": 4, "condition": "Хмарно", "wind": 5, "rain_chance": 30},
    "Львів": {"temp": 2, "condition": "Дощ", "wind": 7, "rain_chance": 70},
    "Одеса": {"temp": 7, "condition": "Мінлива хмарність", "wind": 9, "rain_chance": 20},
    "Харків": {"temp": 1, "condition": "Сніг", "wind": 6, "rain_chance": 55},
    "Дніпро": {"temp": 3, "condition": "Хмарно", "wind": 4, "rain_chance": 25},
    "Чернівці": {"temp": 3, "condition": "Туман", "wind": 3, "rain_chance": 40},
    "Ужгород": {"temp": 5, "condition": "Ясно", "wind": 2, "rain_chance": 10},
    "Івано-Франківськ": {"temp": 1, "condition": "Сніг", "wind": 4, "rain_chance": 60},
    "Кам'янець-Подільський": {"temp": 3, "condition": "Хмарно", "wind": 5, "rain_chance": 35},
    "Луцьк": {"temp": 2, "condition": "Дощ", "wind": 6, "rain_chance": 65},
}

ATTRACTIONS_DATA: dict[str, list[dict]] = {
    "Київ": [
        {"name": "Софійський собор", "category": "history", "hours": 2, "price_uah": 180},
        {"name": "Києво-Печерська лавра", "category": "history", "hours": 3, "price_uah": 250},
        {"name": "Золоті ворота", "category": "history", "hours": 1, "price_uah": 80},
        {"name": "Андріївська церква", "category": "history", "hours": 1, "price_uah": 100},
        {"name": "Національний музей історії України", "category": "museum", "hours": 2, "price_uah": 150},
        {"name": "Пейзажна алея", "category": "nature", "hours": 1, "price_uah": 0},
        {"name": "Бессарабський ринок", "category": "food", "hours": 1, "price_uah": 0},
    ],
    "Львів": [
        {"name": "Площа Ринок і Ратуша", "category": "history", "hours": 2, "price_uah": 50},
        {"name": "Личаківський цвинтар", "category": "history", "hours": 2, "price_uah": 80},
        {"name": "Вірменський собор", "category": "history", "hours": 1, "price_uah": 70},
        {"name": "Латинська катедра", "category": "history", "hours": 1, "price_uah": 60},
        {"name": "Аптека-музей", "category": "museum", "hours": 1, "price_uah": 100},
        {"name": "Парк Високий Замок", "category": "nature", "hours": 2, "price_uah": 0},
        {"name": "Криївка", "category": "food", "hours": 2, "price_uah": 0},
    ],
    "Одеса": [
        {"name": "Потьомкінські сходи", "category": "history", "hours": 1, "price_uah": 0},
        {"name": "Одеський оперний театр", "category": "history", "hours": 2, "price_uah": 200},
        {"name": "Археологічний музей", "category": "museum", "hours": 2, "price_uah": 120},
        {"name": "Ланжерон / Аркадія", "category": "nature", "hours": 3, "price_uah": 0},
        {"name": "Привоз", "category": "food", "hours": 1, "price_uah": 0},
    ],
    "Харків": [
        {"name": "Площа Свободи", "category": "history", "hours": 1, "price_uah": 0},
        {"name": "Благовіщенський собор", "category": "history", "hours": 1, "price_uah": 0},
        {"name": "Історичний музей", "category": "museum", "hours": 2, "price_uah": 90},
        {"name": "Саржин Яр", "category": "nature", "hours": 2, "price_uah": 0},
        {"name": "Центральний ринок", "category": "food", "hours": 1, "price_uah": 0},
    ],
    "Дніпро": [
        {"name": "Набережна Перемоги", "category": "nature", "hours": 2, "price_uah": 0},
        {"name": "Монастирський острів", "category": "history", "hours": 1, "price_uah": 0},
        {"name": "Історичний музей ім. Яворницького", "category": "museum", "hours": 2, "price_uah": 110},
        {"name": "Менора", "category": "history", "hours": 1, "price_uah": 80},
        {"name": "Озерка", "category": "food", "hours": 1, "price_uah": 0},
    ],
    "Чернівці": [
        {"name": "Резиденція митрополитів", "category": "history", "hours": 2, "price_uah": 160},
        {"name": "Ратуша", "category": "history", "hours": 1, "price_uah": 40},
        {"name": "Краєзнавчий музей", "category": "museum", "hours": 2, "price_uah": 90},
        {"name": "Парк Шевченка", "category": "nature", "hours": 1, "price_uah": 0},
        {"name": "Вулиця Кобилянської", "category": "food", "hours": 2, "price_uah": 0},
    ],
    "Ужгород": [
        {"name": "Ужгородський замок", "category": "history", "hours": 2, "price_uah": 120},
        {"name": "Скансен", "category": "museum", "hours": 2, "price_uah": 80},
        {"name": "Липова алея", "category": "nature", "hours": 1, "price_uah": 0},
        {"name": "Боздоський парк", "category": "nature", "hours": 2, "price_uah": 0},
        {"name": "Дегустаційні зали", "category": "food", "hours": 2, "price_uah": 0},
    ],
    "Івано-Франківськ": [
        {"name": "Ратуша", "category": "history", "hours": 1, "price_uah": 50},
        {"name": "Краєзнавчий музей", "category": "museum", "hours": 2, "price_uah": 80},
        {"name": "Міське озеро", "category": "nature", "hours": 1, "price_uah": 0},
        {"name": "Сто метрівка", "category": "history", "hours": 1, "price_uah": 0},
        {"name": "Фабрика їжі", "category": "food", "hours": 2, "price_uah": 0},
    ],
    "Кам'янець-Подільський": [
        {"name": "Фортеця", "category": "history", "hours": 3, "price_uah": 150},
        {"name": "Карвасари", "category": "history", "hours": 1, "price_uah": 40},
        {"name": "Музей старожитностей", "category": "museum", "hours": 1, "price_uah": 70},
        {"name": "Смотрицький каньйон", "category": "nature", "hours": 2, "price_uah": 0},
        {"name": "Стара частина міста", "category": "food", "hours": 2, "price_uah": 0},
    ],
    "Луцьк": [
        {"name": "Замок Любарта", "category": "history", "hours": 2, "price_uah": 100},
        {"name": "Будинок з химерами", "category": "history", "hours": 1, "price_uah": 0},
        {"name": "Художній музей", "category": "museum", "hours": 1, "price_uah": 70},
        {"name": "Парк Лесі Українки", "category": "nature", "hours": 1, "price_uah": 0},
        {"name": "Старий ринок", "category": "food", "hours": 1, "price_uah": 0},
    ],
}

# Вартість доби на одну людину (проживання + харчування + локальний транспорт), грн.
DAILY_COST_UAH: dict[str, dict[str, int]] = {
    "Київ": {"economy": 1400, "standard": 2400, "comfort": 4200},
    "Львів": {"economy": 1200, "standard": 2100, "comfort": 3800},
    "Одеса": {"economy": 1300, "standard": 2300, "comfort": 4000},
    "Харків": {"economy": 1100, "standard": 1900, "comfort": 3400},
    "Дніпро": {"economy": 1100, "standard": 1900, "comfort": 3300},
    "Чернівці": {"economy": 1000, "standard": 1800, "comfort": 3100},
    "Ужгород": {"economy": 1000, "standard": 1750, "comfort": 3000},
    "Івано-Франківськ": {"economy": 1050, "standard": 1850, "comfort": 3200},
    "Кам'янець-Подільський": {"economy": 950, "standard": 1700, "comfort": 2900},
    "Луцьк": {"economy": 950, "standard": 1650, "comfort": 2800},
}

# Приблизні відстані між ключовими містами, км (симетрична матриця, неповна).
DISTANCES_KM: dict[tuple[str, str], int] = {
    ("Київ", "Львів"): 540,
    ("Київ", "Одеса"): 475,
    ("Київ", "Харків"): 480,
    ("Київ", "Дніпро"): 480,
    ("Київ", "Чернівці"): 530,
    ("Київ", "Ужгород"): 790,
    ("Київ", "Івано-Франківськ"): 610,
    ("Київ", "Кам'янець-Подільський"): 420,
    ("Київ", "Луцьк"): 400,
    ("Львів", "Одеса"): 790,
    ("Львів", "Ужгород"): 270,
    ("Львів", "Івано-Франківськ"): 135,
    ("Львів", "Чернівці"): 270,
    ("Львів", "Луцьк"): 150,
    ("Одеса", "Дніпро"): 450,
    ("Харків", "Дніпро"): 220,
    ("Чернівці", "Івано-Франківськ"): 140,
    ("Ужгород", "Івано-Франківськ"): 280,
}


def _distance_km(origin: str, destination: str) -> int:
    """Повертає відстань між містами або евристику, якщо пари немає в таблиці."""
    if origin == destination:
        return 0
    direct = DISTANCES_KM.get((origin, destination)) or DISTANCES_KM.get(
        (destination, origin)
    )
    if direct is not None:
        return direct
    # Груба оцінка, якщо точної пари немає: середня міжміська дистанція.
    return 450


# ── Pydantic-схеми ───────────────────────────────────────────────────────────


class WeatherInput(BaseModel):
    """Параметри запиту прогнозу погоди."""

    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    city: str = Field(
        description='Назва міста України, наприклад "Київ", "Lviv" або "Одеса"'
    )
    days: int = Field(
        default=1,
        description="Кількість днів прогнозу від 1 до 7",
    )

    @field_validator("city")
    @classmethod
    def city_supported(cls, value: str) -> str:
        return _validate_city_field(value)

    @field_validator("days")
    @classmethod
    def days_in_range(cls, value: int) -> int:
        if not 1 <= value <= 7:
            raise ValueError("Кількість днів має бути від 1 до 7")
        return value


class AttractionsInput(BaseModel):
    """Параметри пошуку туристичних локацій."""

    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    city: str = Field(description='Місто, у якому шукати локації, наприклад "Львів"')
    category: Literal["history", "nature", "food", "museum", "all"] = Field(
        default="all",
        description=(
            "Категорія: history (історія), nature (природа), food (їжа), "
            "museum (музеї) або all (усі)"
        ),
    )
    limit: int = Field(
        default=5,
        description="Максимальна кількість локацій у відповіді (1-8)",
    )

    @field_validator("city")
    @classmethod
    def city_supported(cls, value: str) -> str:
        return _validate_city_field(value)

    @field_validator("category")
    @classmethod
    def category_known(cls, value: str) -> str:
        if value not in ATTRACTION_CATEGORIES:
            allowed = ", ".join(ATTRACTION_CATEGORIES)
            raise ValueError(f"Категорія має бути однією з: {allowed}")
        return value

    @field_validator("limit")
    @classmethod
    def limit_in_range(cls, value: int) -> int:
        if not 1 <= value <= 8:
            raise ValueError("Параметр limit має бути від 1 до 8")
        return value


class BudgetInput(BaseModel):
    """Параметри оцінки бюджету поїздки."""

    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    city: str = Field(description='Місто поїздки, наприклад "Одеса"')
    days: int = Field(description="Тривалість поїздки в днях (1-21)")
    travelers: int = Field(default=1, description="Кількість мандрівників (1-8)")
    style: Literal["economy", "standard", "comfort"] = Field(
        default="standard",
        description="Стиль витрат: economy (економ), standard (стандарт), comfort (комфорт)",
    )

    @field_validator("city")
    @classmethod
    def city_supported(cls, value: str) -> str:
        return _validate_city_field(value)

    @field_validator("days")
    @classmethod
    def days_in_range(cls, value: int) -> int:
        if not 1 <= value <= 21:
            raise ValueError("Тривалість поїздки має бути від 1 до 21 дня")
        return value

    @field_validator("travelers")
    @classmethod
    def travelers_in_range(cls, value: int) -> int:
        if not 1 <= value <= 8:
            raise ValueError("Кількість мандрівників має бути від 1 до 8")
        return value

    @field_validator("style")
    @classmethod
    def style_known(cls, value: str) -> str:
        if value not in BUDGET_STYLES:
            allowed = ", ".join(BUDGET_STYLES)
            raise ValueError(f"Стиль бюджету має бути одним із: {allowed}")
        return value


class BookHotelInput(BaseModel):
    """Параметри бронювання готелю — ризикова незворотна дія."""

    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    city: str = Field(description='Місто готелю, наприклад "Львів"')
    hotel_name: str = Field(description='Назва готелю, наприклад "Hotel Lviv"')
    check_in: str = Field(description="Дата заїзду у форматі YYYY-MM-DD")
    nights: int = Field(description="Кількість ночей від 1 до 30")
    guests: int = Field(default=1, description="Кількість гостей від 1 до 8")
    total_cost: float = Field(description="Загальна вартість бронювання в гривнях")

    @field_validator("city")
    @classmethod
    def city_supported(cls, value: str) -> str:
        return _validate_city_field(value)

    @field_validator("hotel_name")
    @classmethod
    def hotel_name_not_empty(cls, value: str) -> str:
        if len(value.strip()) < 2:
            raise ValueError("Назва готелю повинна містити мінімум 2 символи")
        return value.strip()

    @field_validator("check_in")
    @classmethod
    def check_in_iso_date(cls, value: str) -> str:
        parts = value.split("-")
        if len(parts) != 3 or not all(part.isdigit() for part in parts):
            raise ValueError("Дата заїзду має бути у форматі YYYY-MM-DD")
        year, month, day = (int(part) for part in parts)
        if not (2024 <= year <= 2030 and 1 <= month <= 12 and 1 <= day <= 31):
            raise ValueError("Дата заїзду виглядає некоректною")
        return value

    @field_validator("nights")
    @classmethod
    def nights_in_range(cls, value: int) -> int:
        if not 1 <= value <= 30:
            raise ValueError("Кількість ночей має бути від 1 до 30")
        return value

    @field_validator("guests")
    @classmethod
    def guests_in_range(cls, value: int) -> int:
        if not 1 <= value <= 8:
            raise ValueError("Кількість гостей має бути від 1 до 8")
        return value

    @field_validator("total_cost")
    @classmethod
    def cost_positive(cls, value: float) -> float:
        if value <= 0:
            raise ValueError("Вартість бронювання має бути більшою за 0")
        return value


class TransportInput(BaseModel):
    """Параметри пошуку транспорту між містами."""

    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    origin: str = Field(description='Місто відправлення, наприклад "Київ"')
    destination: str = Field(description='Місто прибуття, наприклад "Львів"')
    travelers: int = Field(default=1, description="Кількість пасажирів (1-8)")

    @field_validator("origin", "destination")
    @classmethod
    def city_supported(cls, value: str) -> str:
        return _validate_city_field(value)

    @field_validator("travelers")
    @classmethod
    def travelers_in_range(cls, value: int) -> int:
        if not 1 <= value <= 8:
            raise ValueError("Кількість пасажирів має бути від 1 до 8")
        return value

    @model_validator(mode="after")
    def cities_must_differ(self) -> TransportInput:
        if self.origin == self.destination:
            raise ValueError("Місто відправлення і прибуття мають відрізнятися")
        return self


# ── Tools ────────────────────────────────────────────────────────────────────


@tool(args_schema=WeatherInput)
def get_weather_forecast(city: str, days: int = 1) -> str:
    """Отримати прогноз погоди для міста України.

    Використовуйте цей інструмент, коли користувач питає про погоду,
    температуру, опади або що вдягнути в конкретному місті.
    Не використовуйте його для бюджету, транспорту чи списку пам'яток.

    Приклади запитів:
    - "Яка погода у Львові?"
    - "Чи буде дощ в Одесі найближчі 3 дні?"

    Args:
        city: Назва міста України.
        days: Кількість днів прогнозу (1-7).

    Returns:
        Текстовий прогноз із температурою, умовами та порадою щодо одягу.
    """
    data = WEATHER_DATA[city]
    lines = [
        f"Прогноз для міста {city} на {days} дн.:",
        f"Базова температура: {data['temp']}°C, {data['condition']}.",
        f"Вітер: {data['wind']} м/с, ймовірність опадів: {data['rain_chance']}%.",
    ]
    # Проста варіація по днях, щоб агент міг планувати кілька днів.
    for day in range(1, days + 1):
        temp = data["temp"] + ((day % 3) - 1)
        lines.append(f"День {day}: {temp}°C, {data['condition']}.")

    if data["temp"] <= 2 or data["rain_chance"] >= 60:
        advice = "Варто взяти теплу куртку і водонепроникне взуття."
    elif data["temp"] <= 8:
        advice = "Достатньо демісезонної куртки та зручного взуття."
    else:
        advice = "Підійде легкий одяг, але візьміть кофту на вечір."
    lines.append(f"Порада: {advice}")
    return "\n".join(lines)


@tool(args_schema=AttractionsInput)
def find_attractions(city: str, category: str = "all", limit: int = 5) -> str:
    """Знайти туристичні локації в місті України.

    Використовуйте цей інструмент, коли потрібні пам'ятки, музеї, парки
    або гастрономічні місця. Не використовуйте його для погоди чи бюджету.

    Приклади запитів:
    - "Що подивитися у Львові?"
    - "Порадь музеї в Києві"
    - "Де поїсти в Одесі?"

    Args:
        city: Назва міста.
        category: history, nature, food, museum або all.
        limit: Скільки локацій повернути (1-8).

    Returns:
        Список локацій із категорією, тривалістю візиту та ціною квитка.
    """
    items = ATTRACTIONS_DATA[city]
    if category != "all":
        items = [item for item in items if item["category"] == category]
    items = items[:limit]
    if not items:
        return f"У місті {city} немає локацій категорії '{category}'."

    lines = [f"Локації в місті {city} (категорія: {category}):"]
    for index, item in enumerate(items, start=1):
        price = "безкоштовно" if item["price_uah"] == 0 else f"{item['price_uah']} грн"
        lines.append(
            f"{index}. {item['name']} — {item['category']}, "
            f"~{item['hours']} год, {price}"
        )
    return "\n".join(lines)


@tool(args_schema=BudgetInput)
def estimate_trip_budget(
    city: str,
    days: int,
    travelers: int = 1,
    style: str = "standard",
) -> str:
    """Оцінити бюджет поїздки містом України.

    Використовуйте цей інструмент, коли питають, скільки коштуватиме
    подорож, проживання чи харчування. Інструмент рахує добові витрати
    на місці й не включає міжміський транспорт.

    Приклади запитів:
    - "Скільки коштує 3 дні в Одесі на двох?"
    - "Порахуй економний бюджет на тиждень у Львові"

    Args:
        city: Місто поїздки.
        days: Кількість днів.
        travelers: Кількість людей.
        style: economy, standard або comfort.

    Returns:
        Розбивка бюджету в гривнях.
    """
    daily = DAILY_COST_UAH[city][style]
    lodging = int(daily * 0.55) * days * travelers
    food = int(daily * 0.30) * days * travelers
    local = int(daily * 0.15) * days * travelers
    total = lodging + food + local
    return (
        f"Орієнтовний бюджет: {city}, {days} дн., {travelers} ос., стиль {style}.\n"
        f"Проживання: {lodging} грн\n"
        f"Харчування: {food} грн\n"
        f"Локальний транспорт: {local} грн\n"
        f"Разом без міжміського проїзду: {total} грн\n"
        f"На одну людину: {total // travelers} грн"
    )


@tool(args_schema=TransportInput)
def get_transport_options(origin: str, destination: str, travelers: int = 1) -> str:
    """Порівняти варіанти проїзду між двома містами України.

    Використовуйте цей інструмент, коли користувач планує маршрут
    з одного міста в інше і питає про потяг, автобус, час у дорозі
    або вартість квитків. Не використовуйте для погоди чи пам'яток.

    Приклади запитів:
    - "Як дістатися з Києва до Львова?"
    - "Скільки коштує дорога Одеса — Київ на трьох?"

    Args:
        origin: Місто відправлення.
        destination: Місто прибуття.
        travelers: Кількість пасажирів.

    Returns:
        Варіанти транспорту з часом і ціною.
    """
    distance = _distance_km(origin, destination)
    train_hours = round(distance / 70, 1)
    bus_hours = round(distance / 60, 1)
    car_hours = round(distance / 75, 1)
    train_price = int(distance * 1.6) * travelers
    bus_price = int(distance * 1.3) * travelers
    car_price = int(distance * 4.5)  # пальне на авто, не залежить лінійно від людей

    return (
        f"Маршрут {origin} → {destination}: ~{distance} км, пасажирів: {travelers}.\n"
        f"1. Потяг: ~{train_hours} год, {train_price} грн за всіх.\n"
        f"2. Автобус: ~{bus_hours} год, {bus_price} грн за всіх.\n"
        f"3. Авто: ~{car_hours} год, ~{car_price} грн пальне на всю компанію."
    )


@tool(args_schema=BookHotelInput)
def book_hotel(
    city: str,
    hotel_name: str,
    check_in: str,
    nights: int,
    guests: int = 1,
    total_cost: float = 0.0,
) -> str:
    """Забронювати готель (РИЗИКОВА ДІЯ — потребує підтвердження людини).

    Використовуйте цей інструмент ЛИШЕ коли користувач явно просить
    забронювати, оформити або підтвердити проживання. Не використовуйте
    його для оцінки бюджету чи пошуку пам'яток. Перед фактичним викликом
    граф зупиниться через interrupt() і запитає approve/reject/edit.

    Args:
        city: Місто готелю.
        hotel_name: Назва готелю.
        check_in: Дата заїзду YYYY-MM-DD.
        nights: Кількість ночей.
        guests: Кількість гостей.
        total_cost: Загальна вартість у гривнях.

    Returns:
        Підтвердження mock-бронювання з номером заявки.
    """
    booking_id = f"BK-{city[:3].upper()}-{check_in.replace('-', '')}-{nights}"
    return (
        f"Заброньовано: {hotel_name}, {city}, заїзд {check_in}, "
        f"{nights} ноч., гостей: {guests}, сума {total_cost:.0f} грн. "
        f"Номер броні: {booking_id}."
    )


# Базові tools планувальника (як у ДЗ1).
ALL_TOOLS = [
    get_weather_forecast,
    find_attractions,
    estimate_trip_budget,
    get_transport_options,
]

# Ризиковий tool підключається окремо, бо потребує HITL.
RISKY_TOOLS = [book_hotel]
RISKY_TOOL_NAMES = {tool.name for tool in RISKY_TOOLS}
