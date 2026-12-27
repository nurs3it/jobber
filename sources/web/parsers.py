"""Разбор ответов досок вакансий. Чистые функции: строка ответа → list[Job]."""

from __future__ import annotations

import json
import logging
import re
import xml.etree.ElementTree as ET
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from typing import Any

from sources.web.html import parse, to_text

log = logging.getLogger("jobber")


@dataclass
class Job:
    id: str
    title: str
    link: str
    company: str | None = None
    text: str = ""
    salary: str | None = None
    date: datetime | None = None
    tags: list[str] = field(default_factory=list)


def _own_path(href: str) -> bool:
    """Путь на том же сайте: ровно один «/» в начале. «//evil», «@evil» и «\\» не годятся."""
    return href.startswith("/") and not href.startswith("//") and "\\" not in href


def _each(rows: Iterable, build: Callable[[Any], Job | None]) -> list[Job]:
    """Одна кривая запись пропускается, а не роняет весь источник."""
    jobs = []
    for row in rows:
        try:
            job = build(row)
        except Exception as e:  # noqa: BLE001
            log.warning("запись вакансии не разобрана: %s", type(e).__name__)
            continue
        if job:
            jobs.append(job)
    return jobs


def _date(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        try:
            dt = parsedate_to_datetime(value)
        except (TypeError, ValueError):
            return None
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def _epoch(value: object) -> datetime | None:
    try:
        return datetime.fromtimestamp(int(value), UTC)
    except (TypeError, ValueError, OverflowError):
        return None


def _rss(body: str) -> list[dict[str, str]]:
    items = []
    for item in ET.fromstring(body.strip()).iter("item"):
        row: dict[str, str] = {"tags": ""}
        for child in item:
            tag = child.tag.rsplit("}", 1)[-1]
            value = (child.text or "").strip()
            if tag in ("category", "skills") and value:
                row["tags"] += value + ","
            else:
                row[tag] = value
        items.append(row)
    return items


def _tags(row: dict[str, str]) -> list[str]:
    return [t.strip() for t in row["tags"].split(",") if t.strip()]


def habr(body: str) -> list[Job]:
    def build(row: dict) -> Job:
        text = to_text(row.get("description", ""))
        title = re.search(r"«(.+)»", row.get("title", ""))
        return Job(
            id=row.get("guid") or row.get("link", ""),
            title=title.group(1) if title else row.get("title", ""),
            link=row.get("link", ""), company=row.get("author") or None,
            text=f"{row.get('title', '')}\n{text}", date=_date(row.get("pubDate")),
            tags=re.findall(r"#([\w.+-]+\w)", text))

    return _each(_rss(body), build)


def djinni(body: str) -> list[Job]:
    def build(row: dict) -> Job:
        return Job(id=row.get("guid") or row.get("link", ""), title=row.get("title", ""),
                   link=row.get("link", ""), text=to_text(row.get("description", "")),
                   date=_date(row.get("pubDate")), tags=_tags(row))

    return _each(_rss(body), build)


def weworkremotely(body: str) -> list[Job]:
    def build(row: dict) -> Job:
        company, sep, title = row.get("title", "").partition(": ")
        return Job(
            id=row.get("guid") or row.get("link", ""), title=title if sep else company,
            company=company if sep else None, link=row.get("link", ""),
            text=f"Region: {row.get('region', '')}\n{to_text(row.get('description', ''))}",
            date=_date(row.get("pubDate")), tags=_tags(row))

    return _each(_rss(body), build)


def remoteok(body: str) -> list[Job]:
    def build(row: dict) -> Job | None:
        if not row.get("id") or not row.get("position"):
            return None  # первый элемент — условия использования API
        low, high = int(row.get("salary_min") or 0), int(row.get("salary_max") or 0)
        return Job(
            id=str(row["id"]), title=row["position"], company=row.get("company"),
            link=row.get("url", ""), salary=f"${low}–{high}" if high else None,
            text=f"Location: {row.get('location') or ''}\n{to_text(row.get('description', ''))}",
            date=_date(row.get("date")), tags=row.get("tags") or [])

    return _each(json.loads(body), build)


def remotive(body: str) -> list[Job]:
    def build(row: dict) -> Job:
        return Job(
            id=str(row["id"]), title=row.get("title", ""), company=row.get("company_name"),
            link=row.get("url", ""), salary=row.get("salary") or None,
            text=f"Location: {row.get('candidate_required_location') or ''}\n"
                 f"{to_text(row.get('description', ''))}",
            date=_date(row.get("publication_date")), tags=row.get("tags") or [])

    return _each(json.loads(body).get("jobs", []), build)


def himalayas(body: str) -> list[Job]:
    def build(row: dict) -> Job:
        low, high = row.get("minSalary"), row.get("maxSalary")
        where = ", ".join(row.get("locationRestrictions") or []) or "Worldwide"
        return Job(
            id=row.get("guid", ""), title=row.get("title", ""), company=row.get("companyName"),
            link=row.get("applicationLink") or row.get("guid", ""),
            salary=f"{low or '?'}–{high or '?'} {row.get('currency') or ''}".strip()
            if low or high else None,
            text=f"Location: {where}\n{to_text(row.get('description', ''))}",
            date=_epoch(row.get("pubDate")), tags=row.get("categories") or [])

    return _each(json.loads(body).get("jobs", []), build)


# --- hirehi: публичные список и страница вакансии. Отклик и контакты не открываем. ---

def hirehi_list(body: str) -> list[Job]:
    jobs = []
    for card in parse(body).find_all("job-card"):
        href = card.attrs.get("href", "")
        if card.tag != "a" or not _own_path(href):
            continue
        published = next((n.attrs.get("data-date") for n in card.walk()
                          if n.attrs.get("data-date")), None)
        salary = card.first_text("job-salary-value")
        tags = [n.text() for n in card.find_all("job-tag")]
        title = card.first_text("job-title")
        company = card.first_text("job-company-name-text") or None
        jobs.append(Job(
            id=card.attrs.get("data-id") or href, title=title, company=company,
            link=f"https://hirehi.ru{href}", salary=None if "не указана" in salary else salary,
            date=_date(published), tags=tags,
            text="\n".join(filter(None, [title, company, salary, ", ".join(tags)]))))
    return jobs


def hirehi_detail(body: str) -> str:
    """Только разделы самой вакансии: ниже на странице карточки других."""
    return "\n".join(n.text() for n in parse(body).find_all("vacancy-details-section"))


# --- geekjob: список без года, подробности в JSON-LD на странице вакансии. ---

_MONTHS = ["января", "февраля", "марта", "апреля", "мая", "июня", "июля", "августа",
           "сентября", "октября", "ноября", "декабря"]


def ru_date(value: str, now: datetime) -> datetime | None:
    """«27 декабря» → дата. Если получилась из будущего, это прошлый год."""
    m = re.match(r"\s*(\d{1,2})\s+([а-я]+)", value or "")
    if not m or m.group(2) not in _MONTHS:
        return None
    try:
        dt = datetime(now.year, _MONTHS.index(m.group(2)) + 1, int(m.group(1)),
                      tzinfo=UTC)
        return dt.replace(year=now.year - 1) if dt > now + timedelta(days=2) else dt
    except ValueError:
        return None


def geekjob_list(body: str, now: datetime) -> list[Job]:
    jobs = []
    for li in parse(body).find_all("collection-item"):
        link = next((n for n in li.walk() if n.tag == "a" and "title" in n.classes), None)
        if link is None:
            continue
        href = link.attrs.get("href", "")
        if not _own_path(href):
            continue
        title, company = link.text(), li.first_text("company-name") or None
        salary = li.first_text("salary") or None
        labels = li.first_text("info").split() + [
            n.text() for n in li.walk() if any(c.endswith("-label") for c in n.classes)]
        labels = list(dict.fromkeys(t for t in labels if t and t != salary))
        jobs.append(Job(
            id=href.rsplit("/", 1)[-1], title=title, company=company,
            link=f"https://geekjob.ru{href}", salary=salary,
            date=ru_date(li.first_text("datetime-info"), now),
            text="\n".join(filter(None, [title, company, salary, ", ".join(labels)]))))
    return jobs


def geekjob_detail(body: str) -> str:
    for raw in re.findall(r'<script type="application/ld\+json">(.*?)</script>', body, re.S):
        try:
            data = json.loads(raw, strict=False)
        except ValueError:
            continue
        if isinstance(data, dict) and data.get("@type") == "JobPosting":
            return to_text(data.get("description", ""))
    return "\n".join(n.text() for n in parse(body).walk()
                     if n.attrs.get("id") == "vacancy-description")
