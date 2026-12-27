"""Эвристический предфильтр — первая ступень детекции вакансий (до LLM, экономит токены).

`evaluate()` отвечает, прошло ли сообщение, и почему нет. Все слова берутся из config.yaml.
Требования вроде автотестов или незнакомых библиотек предфильтр не оценивает: это дело LLM.
"""

from __future__ import annotations

import re
from functools import lru_cache
from typing import Any

from core.models import RawMessage

# Коды причин отсева — часть формата инбокса.
NO_ROLE = "нет роли или стека"
NO_HIRE = "нет признака найма"
EMPTY = "пустое сообщение"


@lru_cache(maxsize=4096)
def _pattern(term: str) -> re.Pattern[str]:
    """Слово целиком слева; справа — тоже, если кончается латиницей или цифрой.

    Кириллические основы так ловят окончания («фронтенд» → «фронтендер»),
    а «react» не срабатывает на «reaction».
    """
    term = term.lower().replace("ё", "е")
    tail = r"(?![a-z0-9])" if re.search(r"[a-z0-9]$", term) else ""
    head = r"(?<!\w)" if re.match(r"\w", term) else ""
    return re.compile(head + re.escape(term) + tail)


def _norm(text: str) -> str:
    """Нижний регистр, «ё» как «е», переносы и неразрывные пробелы как один пробел."""
    return " ".join(text.lower().replace("ё", "е").split())


def _find(text: str, terms: list[str] | None) -> str | None:
    for term in terms or []:
        term = str(term).strip()
        if term and _pattern(term).search(text):
            return term
    return None


def role_terms(config: dict[str, Any]) -> list[str]:
    """filters.roles + prefilter.role_keywords, дополненные синонимами из конфига."""
    pf = config.get("prefilter", {})
    base = list(config.get("filters", {}).get("roles") or []) + list(pf.get("role_keywords") or [])
    synonyms = {str(k).lower(): v for k, v in (pf.get("synonyms") or {}).items()}
    out = list(base)
    for role in base:
        low = str(role).lower()
        for key, variants in synonyms.items():
            if _pattern(key).search(low):
                out.extend(variants)
    return out


def evaluate(
    message: RawMessage, config: dict[str, Any], *, job_board: bool = False
) -> tuple[bool, str]:
    """(прошло, причина отсева). Для досок вакансий признак найма не требуется."""
    pf = config.get("prefilter", {})
    if not pf.get("enabled", True):
        return True, ""

    text = _norm(" ".join([message.title or "", message.company or "", message.text or "",
                           *message.tags]))
    if not text:
        return False, EMPTY

    roles = role_terms(config)
    role_area = text
    if job_board:
        role_area = _norm(" ".join([message.title or "", *message.tags]))
    has_role = not roles or _find(role_area, roles) is not None
    has_hire = job_board or _find(text, pf.get("hire_signals")) is not None
    if not has_role:
        return False, NO_ROLE
    noise = None if job_board else _find(text, pf.get("noise_markers"))
    if noise:
        return False, f"не вакансия: {noise}"
    if not has_hire:
        return False, NO_HIRE

    filters = config.get("filters", {})
    checks = (
        ("резюме соискателя", None if job_board else pf.get("resume_markers")),
        ("стоп-слово", list(pf.get("stop_words") or []) + list(filters.get("stop_factors") or [])),
        ("исключённый работодатель", filters.get("excluded_companies")),
        ("гео-ограничение", pf.get("geo_blockers")),
    )
    for label, terms in checks:
        hit = _find(text, terms)
        if hit:
            return False, f"{label}: {hit}"
    return True, ""


def half_match(message: RawMessage, config: dict[str, Any], reason: str) -> bool:
    """Есть ли в отсеянном хоть половина правила (роль или найм): такое стоит сохранить."""
    if reason not in (NO_ROLE, NO_HIRE):
        return reason != EMPTY
    text = _norm(message.text or "")
    if reason == NO_HIRE:
        return bool(role_terms(config))
    return _find(text, config.get("prefilter", {}).get("hire_signals")) is not None


def looks_like_vacancy(message: RawMessage, config: dict[str, Any]) -> bool:
    """True, если сообщение похоже на вакансию."""
    pf = config.get("prefilter", {})
    if pf.get("enabled", True) and "hire_signals" not in pf:
        return _legacy_match(message, pf)
    return evaluate(message, config)[0]


def _legacy_match(message: RawMessage, pf: dict[str, Any]) -> bool:
    """Прежнее правило «любое ключевое слово»: только для конфигов без hire_signals."""
    text = (message.text or "").lower()
    keywords = list(pf.get("keywords_ru", [])) + list(pf.get("keywords_en", []))
    keywords += [f"#{t}" for t in pf.get("hashtags", []) if t]
    return any(kw and kw.lower() in text for kw in keywords)
