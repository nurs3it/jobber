"""WebSource — доска вакансий по интерфейсу JobSource: один «диалог», сообщения — вакансии.

Только чтение публичных адресов, которые не закрыты robots.txt (кроме Remotive, см.
config.yaml). Редкие запросы, честный User-Agent без личных данных, без входа и cookies.
"""

from __future__ import annotations

import asyncio
import logging
import urllib.request
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote, urlsplit

from core.interfaces import Capabilities
from core.models import Dialog, DialogKind, RawMessage
from matching.prefilter import evaluate
from sources.web import parsers
from sources.web.parsers import Job

log = logging.getLogger("jobber")
USER_AGENT = "jobber/1.1"
MAX_BYTES = 16 * 1024 * 1024  # доски Cloudflare и OKX весят больше 9 МБ
DELAY = 2.0  # между запросами к одному сайту, секунды
MAX_PAGES = 5  # страниц на запрос, если выдача листается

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
    "greenhouse": ("https://boards-api.greenhouse.io/v1/boards/{}/jobs?content=true",
                   parsers.greenhouse),
    "ashby": ("https://api.ashbyhq.com/posting-api/job-board/{}?includeCompensation=true",
              parsers.ashby),
    "lever": ("https://api.lever.co/v0/postings/{}?mode=json", parsers.lever),
    "hackernews": ("https://hn.algolia.com/api/v1/search_by_date"
                   "?tags=story,author_whoishiring&hitsPerPage=10", parsers.hackernews),
    "web3career": ("https://web3.career/{}+remote-jobs", parsers.web3career),
    "ycombinator": ("https://www.ycombinator.com/jobs/role/{}/remote", parsers.ycombinator),
}
# Запрос — доска одной компании. Пустая или закрытая доска — обычное дело, а не сбой источника.
BOARDS = {"greenhouse", "ashby", "lever"}
HN_COMMENTS = ("https://hn.algolia.com/api/v1/search_by_date"
               "?tags=comment,story_{}&hitsPerPage=1000")
# Где в списке только карточка и текст надо брать со страницы вакансии.
DETAILS: dict[str, Callable[[str], str]] = {
    "hirehi": parsers.hirehi_detail,
    "geekjob": parsers.geekjob_detail,
    "web3career": parsers.geekjob_detail,  # тот же JSON-LD JobPosting
}


def same_site(url: str, origin: str) -> bool:
    """https и тот же хост, что у origin (с www или без)."""
    try:
        parts, base = urlsplit(url), urlsplit(origin)
        host, expected = parts.hostname or "", base.hostname or ""
    except ValueError:
        return False
    return parts.scheme == "https" and host.removeprefix("www.") == expected.removeprefix("www.")


class _SameSiteRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not same_site(newurl, req.full_url):
            raise ValueError("редирект на чужой хост отклонён")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_opener = urllib.request.build_opener(_SameSiteRedirect)


def fetch(url: str) -> str:
    if urlsplit(url).scheme != "https":
        raise ValueError("только https")
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with _opener.open(request, timeout=30) as response:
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

    async def _lists(self) -> AsyncIterator[list[Job]]:
        """Списки вакансий по запросам. С фильтром страны (himalayas) читаем все страницы:
        выдача короткая и отсортирована по дате не строго."""
        if self.name in BOARDS:
            async for jobs in self._boards():
                yield jobs
            return
        if self.name == "hackernews":
            story = parsers.hn_story(await self._get(SITES[self.name][0]))
            yield parsers.hackernews(await self._get(HN_COMMENTS.format(story)), story)
            return
        parse = SITES[self.name][1]
        country = self._cfg.get("country") if self.name == "himalayas" else None
        for url in self._urls():
            if country:
                url += f"&country={quote(str(country), safe='')}"
            for page in range(1, (MAX_PAGES if country else 1) + 1):
                body = await self._get(url if page == 1 else f"{url}&page={page}")
                jobs = parse(body, datetime.now(UTC)) if self.name == "geekjob" else parse(body)
                if not jobs and country:
                    break  # страницы кончились или для страны ничего нет
                if not jobs:
                    raise ValueError("в ответе нет вакансий: возможно, сайт сменил разметку")
                yield jobs

    async def _boards(self) -> AsyncIterator[list[Job]]:
        urls, failed = self._urls(), 0
        for url in urls:
            try:
                jobs = SITES[self.name][1](await self._get(url))
            except Exception as e:  # noqa: BLE001 — одна доска не останавливает остальные
                failed += 1
                log.warning("%s: доска не открылась: %s: %s", self.name, url, type(e).__name__)
                continue
            yield jobs
        if urls and failed == len(urls):
            raise ValueError("ни одна доска не открылась")

    async def search(self, query: str) -> AsyncIterator[RawMessage]:  # pragma: no cover
        raise NotImplementedError("поиск не поддерживается")
        yield

    async def iter_new_messages(
        self, dialog: Dialog, cursor: str | None, *, since: datetime | None = None
    ) -> AsyncIterator[RawMessage]:
        detail = DETAILS.get(self.name)
        budget = int(self._cfg.get("max_details", 15))
        seen: set[str] = set()
        async for jobs in self._lists():
            for job in jobs:
                if not job.id or job.id in seen or self.known(job.id):
                    continue
                seen.add(job.id)
                if since and job.date and job.date < since:
                    continue
                try:
                    msg = self._message(job)
                except ValueError as e:  # pydantic: кривые поля одной записи
                    log.warning("%s: запись пропущена: %s", self.name, type(e).__name__)
                    continue
                # Страницу вакансии открываем только тем, что прошли фильтр по карточке.
                if detail and evaluate(msg, self._config, job_board=True)[0]:
                    if budget <= 0:
                        continue  # возьмём в следующий проход
                    budget -= 1
                    if not same_site(job.link, SITES[self.name][0]):
                        continue
                    try:
                        text = detail(await self._get(job.link))
                    except Exception as e:  # noqa: BLE001 — одна страница, повторим позже
                        log.warning("%s: страница не открылась: %s", self.name, type(e).__name__)
                        continue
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
