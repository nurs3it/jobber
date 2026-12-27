"""Дешёвое извлечение полей из текста вакансии: заголовок, компания, зарплата, контакты."""

from __future__ import annotations

import re

# Повторы ограничены: без этого поиск квадратичен на длинной строке цифр или букв.
_EMAIL = re.compile(
    r"[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9-]{1,63}(?:\.[A-Za-z0-9-]{1,63}){0,8}\.[A-Za-z]{2,24}")
_USER = re.compile(r"(?<![\w@/.])@([A-Za-z][A-Za-z0-9_]{3,31})")
_URL = re.compile(r"https?://[^\s<>\"')\]]+")
_FORM = re.compile(
    r"forms\.gle|docs\.google\.com/forms|forms\.yandex|typeform\.com|tally\.so|airtable\.com|"
    r"/apply|/careers?/|/vacanc|/jobs?/", re.I)
_NUM = r"\d[\d\s.,]{0,14}\s?[kк]?"
_CUR = r"(?:₽|руб\.?|тг|тенге|₸|\$|€|usd|eur|rub|kzt)"
_SALARY = re.compile(
    rf"(?:(?:от|до|from|up to)\s+)?(?:[$€]\s?{_NUM}(?:\s?[-–—]\s?[$€]?\s?{_NUM})?"
    rf"|{_NUM}(?:\s?[-–—]\s?{_NUM})?\s?{_CUR})", re.I)
_COMPANY = re.compile(r"^\W*(?:компания|company)\s*[:—–-]\s*(.{2,80})$", re.I | re.M)


def title_of(text: str) -> str:
    """Первая содержательная строка (не одни хэштеги)."""
    for line in (text or "").splitlines():
        line = line.strip(" *_`•-—–\t")
        words = [w for w in line.split() if not w.startswith("#")]
        line = line.lstrip("# ")
        if len(" ".join(words)) >= 4:
            return line[:140]
    return (text or "").strip()[:140]


def company_of(text: str) -> str | None:
    m = _COMPANY.search(text or "")
    return m.group(1).strip(" *_.") if m else None


def salary_of(text: str) -> str | None:
    m = _SALARY.search(text or "")
    return m.group(0).strip() if m else None


def contacts_of(text: str, urls: list[str] | None = None) -> list[str]:
    """@username, email и ссылки на формы и страницы отклика, без повторов."""
    text = text or ""
    found = _EMAIL.findall(text) + [f"@{u}" for u in _USER.findall(text)]
    for url in [*_URL.findall(text), *(urls or [])]:
        url = url.rstrip(".,;:")
        if _FORM.search(url) or url.startswith(("https://t.me/", "mailto:")):
            found.append(url)
    return list(dict.fromkeys(found))[:10]
