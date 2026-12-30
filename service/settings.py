"""Описание всех настроек config.yaml для админки: подпись, тип, проверка."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class Field:
    path: str
    label: str
    kind: str  # bool | int | float | str | opt | lines | time | choice
    lo: float = 0
    hi: float = 0
    choices: tuple[str, ...] = ()
    hint: str = ""


def _source(name: str, *extra: Field) -> list[Field]:
    return [Field(f"sources.{name}.enabled", "включён", "bool"),
            Field(f"sources.{name}.interval_minutes", "интервал, минут", "int", 1, 1440), *extra]


def _depth(name: str) -> Field:
    return Field(f"sources.{name}.depth_days", "глубина, дней", "int", 1, 365)


def _queries(name: str, label: str) -> Field:
    return Field(f"sources.{name}.queries", label, "lines")


SECTIONS: list[tuple[str, list[Field]]] = [
    ("Расписание", [
        Field("schedule.enabled", "автосбор включён", "bool"),
        Field("digest.schedule_time", "время ежедневного дайджеста", "time",
              hint="после смены выполните jobber schedule on"),
    ]),
    ("О себе", [
        Field("profile.name", "имя", "str"), Field("profile.telegram", "Telegram", "str"),
        Field("profile.email", "email", "str"), Field("profile.phone", "телефон", "str"),
        Field("profile.github", "GitHub", "str"), Field("profile.linkedin", "LinkedIn", "str"),
    ]),
    ("Что ищем", [
        Field("filters.roles", "роли и стек", "lines"),
        Field("prefilter.role_keywords", "дополнительные слова роли", "lines"),
        Field("prefilter.enabled", "предфильтр включён", "bool"),
        Field("prefilter.hire_signals", "признаки найма", "lines"),
        Field("prefilter.noise_markers", "признаки не вакансии (подборки, отчёты)", "lines"),
        Field("prefilter.stop_words", "стоп-слова", "lines"),
        Field("filters.stop_factors", "стоп-факторы", "lines"),
        Field("prefilter.resume_markers", "признаки резюме соискателя", "lines"),
        Field("filters.excluded_companies", "исключённые работодатели", "lines"),
        Field("prefilter.geo_blockers", "гео-ограничения", "lines"),
    ]),
    ("Условия", [
        Field("filters.location", "город", "opt"),
        Field("filters.remote_only", "только удалённо", "bool"),
        Field("filters.relocation_ok", "релокация подходит", "bool"),
        Field("filters.preferred_work_format", "форматы работы", "lines"),
        Field("filters.english", "английский", "choice",
              choices=("", "A1", "A2", "B1", "B2", "C1", "C2")),
        Field("filters.salary_min", "минимальная зарплата", "opt_int", 0, 10**9),
        Field("filters.salary_currency", "валюта", "opt"),
    ]),
    ("Глубина", [
        Field("first_pass.depth_days", "дней истории при первом проходе", "int", 1, 365),
        Field("first_pass.max_messages_per_dialog", "лимит сообщений на чат", "int", 1, 5000),
        Field("first_pass.ask_on_onboard", "спрашивать глубину при настройке", "bool"),
    ]),
    ("Telegram", _source(
        "telegram",
        Field("sources.telegram.include_archived", "читать архив", "bool"),
        Field("sources.telegram.include_private", "читать личные переписки и ботов", "bool"),
        Field("sources.telegram.exclude_dialogs", "исключённые чаты", "lines",
              hint="@username, id или точное название"),
        Field("sources.telegram.delay_between_requests", "пауза между запросами, с", "float",
              0, 30),
        Field("sources.telegram.request_page_size", "сообщений между паузами", "int", 1, 1000),
    )),
    ("hirehi.ru", _source("hirehi", _queries("hirehi", "разделы"),
                          Field("sources.hirehi.max_details", "страниц вакансий за проход",
                                "int", 0, 50))),
    ("Хабр Карьера", _source("habr", _queries("habr", "поисковые запросы"))),
    ("geekjob", _source("geekjob")),
    ("djinni", _source("djinni", _queries("djinni", "primary_keyword"))),
    ("Himalayas", _source(
        "himalayas", _queries("himalayas", "поисковые запросы"),
        Field("sources.himalayas.country", "страна", "opt",
              hint="код, например KZ: только вакансии, открытые для неё"))),
    ("We Work Remotely", _source("weworkremotely", _queries("weworkremotely", "категории RSS"))),
    ("Remote OK", _source("remoteok")),
    ("Remotive", _source("remotive", _queries("remotive", "категории"))),
    ("Greenhouse (доски компаний)", _source(
        "greenhouse", _queries("greenhouse", "адреса досок"), _depth("greenhouse"))),
    ("Ashby (доски компаний)", _source(
        "ashby", _queries("ashby", "адреса досок"), _depth("ashby"))),
    ("Lever (доски компаний)", _source(
        "lever", _queries("lever", "адреса досок"), _depth("lever"))),
    ("Hacker News: Who is hiring", _source("hackernews", _depth("hackernews"))),
    ("web3.career", _source(
        "web3career", _queries("web3career", "разделы"), _depth("web3career"))),
    ("Y Combinator", _source("ycombinator", _queries("ycombinator", "роли"))),
    ("LinkedIn (письма Job Alerts)", _source(
        "linkedin",
        Field("sources.linkedin.imap_host", "IMAP-сервер", "str"),
        Field("sources.linkedin.imap_folder", "папка", "str"),
        Field("sources.linkedin.sender", "отправитель писем", "str"),
    )),
    ("Оценка и письма", [
        Field("scoring.min_score", "минимальный балл", "int", 0, 100),
        Field("scoring.cover_letter_threshold", "балл для письма", "int", 0, 100),
        Field("cover_letter.tone", "тон", "str"),
        Field("cover_letter.max_sentences", "максимум предложений", "int", 1, 30),
        Field("cover_letter.language", "язык", "choice", choices=("ru", "en", "auto")),
        Field("llm.model", "модель для автономного пути", "str"),
        Field("llm.max_tokens", "лимит токенов ответа", "int", 64, 64000),
    ]),
    ("Дайджест, инбокс, логи", [
        Field("digest.vault_path", "путь к Obsidian vault", "str"),
        Field("digest.subfolder", "подпапка", "str"),
        Field("digest.filename_format", "имя файла", "str"),
        Field("digest.dedup_similarity", "порог дублей, 0.5-1", "float", 0.5, 1),
        Field("inbox.keep_filtered_days", "хранить отсеянные, дней", "int", 1, 365),
        Field("admin.port", "порт админки", "int", 1024, 65535),
        Field("logging.level", "уровень логов", "choice",
              choices=("DEBUG", "INFO", "WARNING", "ERROR")),
        Field("logging.rotate_max_bytes", "размер файла лога, байт", "int", 10_000, 10**8),
        Field("logging.rotate_backups", "сколько файлов хранить", "int", 0, 50),
    ]),
]


def get_value(config: dict[str, Any], path: str) -> Any:
    node: Any = config
    for key in path.split("."):
        node = node.get(key) if isinstance(node, dict) else None
    return node


def parse_value(field: Field, raw: str | None) -> Any:
    """Строка из формы → значение. ValueError с подписью поля, если не подходит."""
    if field.kind == "bool":
        return raw is not None
    text = (raw or "").strip()
    if field.kind == "lines":
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        if len(lines) > 500 or any(len(line) > 200 for line in lines):
            raise ValueError(f"{field.label}: слишком длинный список")
        return lines
    if len(text) > 300 or "\n" in text:
        raise ValueError(f"{field.label}: слишком длинное значение")
    if field.kind in ("opt", "opt_int", "choice") and not text:
        return None
    if field.kind in ("int", "float", "opt_int"):
        try:
            number = float(text) if field.kind == "float" else int(text)
        except ValueError:
            raise ValueError(f"{field.label}: нужно число") from None
        if not field.lo <= number <= field.hi:
            raise ValueError(f"{field.label}: от {field.lo:g} до {field.hi:g}")
        return number
    if field.kind == "time" and not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", text):
        raise ValueError(f"{field.label}: формат ЧЧ:ММ")
    if field.kind == "choice" and text not in field.choices:
        raise ValueError(f"{field.label}: недопустимое значение")
    if field.path == "digest.filename_format" and ("/" in text or not text):
        raise ValueError(f"{field.label}: имя файла без /")
    return text


def changes(form: Any, config: dict[str, Any]) -> dict[str, Any]:
    """Только то, что отличается от текущего: config.yaml не переписывается лишним."""
    out: dict[str, Any] = {}
    for _, fields in SECTIONS:
        for field in fields:
            if field.kind != "bool" and field.path not in form:
                continue
            value = parse_value(field, form.get(field.path))
            old = get_value(config, field.path)
            empty = old is None and value in ("", [], False)
            if value != old and not empty:
                out[field.path] = value
    return out
