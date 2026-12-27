"""WebSource — доска вакансий по интерфейсу JobSource: один «диалог», сообщения — вакансии.

Только чтение публичных адресов, которые не закрыты robots.txt (кроме Remotive, см.
config.yaml). Редкие запросы, честный User-Agent без личных данных, без входа и cookies.
"""

from __future__ import annotations

import asyncio
import urllib.request
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote

from core.interfaces import Capabilities
from core.models import Dialog, DialogKind, RawMessage
from matching.prefilter import evaluate
from sources.web import parsers
from sources.web.parsers import Job

USER_AGENT = "jobber/1.1"
MAX_BYTES = 8 * 1024 * 1024
DELAY = 2.0  # между запросами к одному сайту, секунды

# имя → (шаблон адреса списка, разбор списка)
SITES: dict[str, tuple[str, Callable]] = {
    "hirehi": ("https://hirehi.ru/vacancies/{}", parsers.hirehi_list),
    "habr": ("https://career.habr.com/vacancies/rss?q={}", parsers.habr),
    "geekjob": ("https://geekjob.ru/vacancies", parsers.geekjob_list),
    "djinni": ("https://djinni.co/jobs/rss/?primary_keyword={}", parsers.djinni),
    "himalayas": ("https://himalayas.app/jobs/api/search?q={}&sort=recent", parsers.himalayas),
    "weworkremotely": ("https://weworkremotely.com/categories/{}.rss", parsers.weworkremotely),
    "remoteok": ("https://remoteok.com/api", parsers.remoteok),
    "remotive": ("https://remotive.com/api/remote-jobs?category={}&limit=50", parsers.remotive),
}
# Где в списке только карточка и текст надо брать со страницы вакансии.
DETAILS: dict[str, Callable[[str], str]] = {
    "hirehi": parsers.hirehi_detail,
    "geekjob": parsers.geekjob_detail,
}


def fetch(url: str) -> str:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=30) as response:
        body = response.read(MAX_BYTES + 1)
    if len(body) > MAX_BYTES:
        raise ValueError(f"слишком большой ответ: {url}")
    return body.decode("utf-8", errors="replace")


class WebSource:
    def __init__(
        self, name: str, config: dict[str, Any], fetcher: Callable[[str], str] | None = None
    ) -> None:
        if name not in SITES:
            raise ValueError(f"неизвестный источник: {name}")
        self.name = name
        self.requests = 0
        self.known: Callable[[str], bool] = lambda _id: False
        self._config = config
        self._cfg = config.get("sources", {}).get(name, {})
        self._fetch = fetcher or fetch
        self._delay = 0.0 if fetcher else DELAY

    @property
    def capabilities(self) -> Capabilities:
        return Capabilities(can_scan=True, can_search=False, can_apply=False)

    async def connect(self) -> None:
        return None

    async def close(self) -> None:
        return None

    async def iter_dialogs(self, include_archived: bool = True) -> AsyncIterator[Dialog]:
        yield Dialog(source=self.name, id=self.name, title=self.name, kind=DialogKind.channel)

    async def _get(self, url: str) -> str:
        if self.requests:
            await asyncio.sleep(self._delay)
        self.requests += 1
        return await asyncio.to_thread(self._fetch, url)

    def _urls(self) -> list[str]:
        template = SITES[self.name][0]
        if "{}" not in template:
            return [template]
        return [template.format(quote(str(q), safe="")) for q in self._cfg.get("queries") or []]

    async def search(self, query: str) -> AsyncIterator[RawMessage]:  # pragma: no cover
        raise NotImplementedError("поиск не поддерживается")
        yield

    async def iter_new_messages(
        self, dialog: Dialog, cursor: str | None, *, since: datetime | None = None
    ) -> AsyncIterator[RawMessage]:
        parse = SITES[self.name][1]
        detail = DETAILS.get(self.name)
        budget = int(self._cfg.get("max_details", 15))
        seen: set[str] = set()
        for url in self._urls():
            body = await self._get(url)
            jobs = (parse(body, datetime.now(UTC)) if self.name == "geekjob" else parse(body))
            if not jobs:
                raise ValueError("в ответе нет вакансий: возможно, сайт сменил разметку")
            for job in jobs:
                if not job.id or job.id in seen or self.known(job.id):
                    continue
                seen.add(job.id)
                if since and job.date and job.date < since:
                    continue
                msg = self._message(job)
                # Страницу вакансии открываем только тем, что прошли фильтр по карточке.
                if detail and evaluate(msg, self._config, job_board=True)[0]:
                    if budget <= 0:
                        continue  # возьмём в следующий проход
                    budget -= 1
                    text = detail(await self._get(job.link))
                    msg.text = f"{msg.text}\n\n{text}".strip()
                yield msg

    def _message(self, job: Job) -> RawMessage:
        return RawMessage(
            source=self.name, dialog_id=self.name, message_id=job.id,
            date=job.date or datetime.now(UTC), text=job.text, link=job.link,
            title=job.title, company=job.company, salary=job.salary, tags=job.tags,
            # hirehi показывает контакты только после «Перейти к отклику» (есть лимит).
            needs_click=self.name == "hirehi",
        )
