"""Daily collection settings, stored outside the release."""
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from threading import Lock
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


DEFAULT_SEARCH_LIMIT = 5


MODES = {"news": "Резонансные новости", "popular": "Популярные события",
         "experts": "Публикации экспертов"}


def validate_search_limit(value):
    if type(value) is not int or value < 0:
        raise ValueError("Лимит поиска должен быть целым неотрицательным числом.")
    return value


def parse_search_limit(text):
    if not text.isascii() or not text.isdecimal():
        raise ValueError("Укажи целое число запросов (0 — отключить сбор).")
    return validate_search_limit(int(text))


def parse_times(text):
    times = [part.strip() for part in re.split(r"[,;\s]+", text.strip()) if part.strip()]
    if not times or any(not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", value) for value in times):
        raise ValueError("Укажи время в формате ЧЧ:ММ, например 10:00, 18:00.")
    return tuple(sorted(set(times)))


@dataclass(frozen=True)
class Schedule:
    enabled: bool = False
    times: tuple = ("10:00",)
    timezone: str = "Europe/Moscow"
    mode: str = "news"
    query: str = ""
    recipient_id: int | None = None
    catch_up_minutes: int = 60
    max_search_requests: int = DEFAULT_SEARCH_LIMIT

    def __post_init__(self):
        validate_search_limit(self.max_search_requests)
        if type(self.enabled) is not bool:
            raise ValueError("enabled в расписании должен быть true или false.")
        if not isinstance(self.times, (tuple, list)) or any(not isinstance(v, str) for v in self.times):
            raise ValueError("times должен быть списком времени ЧЧ:ММ.")
        object.__setattr__(self, "times", parse_times(",".join(self.times)))
        try:
            ZoneInfo(self.timezone)
        except (TypeError, ValueError, ZoneInfoNotFoundError) as error:
            raise ValueError("Некорректный часовой пояс расписания.") from error
        if self.mode not in MODES:
            raise ValueError("Режим расписания: news, popular или experts.")
        if not isinstance(self.query, str) or len(self.query) > 330:
            raise ValueError("Тема расписания должна быть строкой до 330 символов.")
        if self.recipient_id is not None and (type(self.recipient_id) is not int or self.recipient_id <= 0):
            raise ValueError("recipient_id должен быть положительным Telegram ID редактора.")
        if type(self.catch_up_minutes) is not int or not 0 <= self.catch_up_minutes <= 1440:
            raise ValueError("catch_up_minutes должен быть целым числом от 0 до 1440.")

    def due(self, now):
        """Latest slot within the catch-up window, identified by local wall time."""
        local = now.astimezone(ZoneInfo(self.timezone))
        candidates = []
        for day in (local.date() - timedelta(days=1), local.date()):
            for value in self.times:
                hour, minute = map(int, value.split(":"))
                scheduled = datetime(day.year, day.month, day.day, hour, minute,
                                     tzinfo=local.tzinfo)
                if scheduled <= local:
                    candidates.append(scheduled)
        if not candidates:
            return None
        slot = max(candidates)
        if slot <= local < slot + timedelta(minutes=max(1, self.catch_up_minutes)):
            return slot
        return None


class ScheduleSettings:
    def __init__(self, path: Path):
        self.path = path
        self.lock = Lock()

    def load(self):
        if not self.path.exists():
            return Schedule()
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                raise ValueError("Настройки расписания должны быть объектом.")
            return Schedule(**data)
        except (TypeError, OSError, ValueError) as error:
            raise ValueError(f"Некорректные настройки расписания: {error}") from error

    def update(self, **changes):
        with self.lock:
            settings = replace(self.load(), **changes)
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with NamedTemporaryFile("w", dir=self.path.parent, encoding="utf-8", delete=False) as file:
                json.dump(asdict(settings), file, ensure_ascii=False, indent=2)
                file.write("\n")
            os.replace(file.name, self.path)
            return settings
