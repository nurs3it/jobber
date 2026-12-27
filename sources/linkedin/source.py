"""LinkedIn — только письма Job Alerts из почты пользователя (IMAP, только чтение).

В сам LinkedIn jobber не ходит: без входа, cookies и обхода защиты, иначе аккаунт
могут заблокировать. Письма открываются в readonly-режиме через BODY.PEEK, поэтому не
помечаются прочитанными. Пароль приложения — в .env (LINKEDIN_IMAP_PASSWORD).
"""

from __future__ import annotations

import asyncio
import email
import imaplib
import logging
import re
import ssl
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime, timedelta
from email.message import Message
from email.utils import parsedate_to_datetime
from typing import Any

from dotenv import dotenv_values

from core.interfaces import Capabilities
from core.models import Dialog, DialogKind, RawMessage
from core.paths import env_path
from sources.web.html import Node, parse

log = logging.getLogger("jobber")
DEFAULT_HOST = "imap.gmail.com"
_JOB = re.compile(r"linkedin\.com/(?:comm/)?jobs/view/(?:[^/?\s\"]*?-)?(\d{6,})")


def parse_alert(msg: Message) -> list[dict[str, str]]:
    """Вакансии из письма Job Alert: id, название, компания и место."""
    markup = ""
    for part in msg.walk():
        if part.get_content_type() == "text/html":
            payload = part.get_payload(decode=True) or b""
            try:
                markup += payload.decode(part.get_content_charset() or "utf-8", errors="replace")
            except LookupError:  # неизвестная кодировка в письме
                markup += payload.decode("utf-8", errors="replace")
    root = parse(markup)
    jobs: dict[str, dict[str, str]] = {}
    for node in root.walk():
        match = _JOB.search(node.attrs.get("href", "")) if node.tag == "a" else None
        if not match:
            continue
        lines = node.text().split("\n")
        if not lines[0]:
            continue  # ссылка на логотипе
        job = jobs.setdefault(match.group(1), {"id": match.group(1), "title": "", "about": ""})
        if not job["title"]:
            job["title"] = lines[0]
            job["about"] = "\n".join(lines[1:]) or _context(root, node)
    return list(jobs.values())


def _context(root: Node, link: Node) -> str:
    """Подпись «компания · место» рядом со ссылкой: ближайший блок только с этой вакансией."""
    parents = {child: node for node in root.walk() for child in node.children
               if isinstance(child, Node)}
    node = link
    while node in parents:
        node = parents[node]
        ids = {m.group(1) for n in node.walk() if (m := _JOB.search(n.attrs.get("href", "")))}
        if len(ids) > 1:
            break
        extra = [line for line in node.text().split("\n") if line != link.text()]
        if extra:
            return "\n".join(extra[:3])
    return ""


def _fetch_mail(cfg: dict[str, Any], since: datetime) -> list[bytes]:
    # Из файла, а не из окружения: load_dotenv не перезаписывает уже загруженный старый пароль.
    env = dotenv_values(env_path()) if env_path().exists() else {}
    user, password = env.get("LINKEDIN_IMAP_USER"), env.get("LINKEDIN_IMAP_PASSWORD")
    if not (user and password):
        raise RuntimeError("нет LINKEDIN_IMAP_USER / LINKEDIN_IMAP_PASSWORD в .env")
    host = str(cfg.get("imap_host") or DEFAULT_HOST)
    bound = env.get("LINKEDIN_IMAP_HOST") or DEFAULT_HOST
    if host.strip().lower() != bound.strip().lower():
        raise RuntimeError("пароль IMAP введён для другого сервера: задайте его заново "
                           "(jobber admin) или укажите LINKEDIN_IMAP_HOST в .env")
    months = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()
    date = f"{since.day:02d}-{months[since.month - 1]}-{since.year}"
    sender = str(cfg.get("sender", "jobalerts-noreply@linkedin.com")).replace('"', "")
    box = imaplib.IMAP4_SSL(
        host, timeout=30,
        ssl_context=ssl.create_default_context())  # без него сертификат не проверяется
    try:
        box.login(user, password)
        folder = str(cfg.get("imap_folder", "INBOX")).replace('"', "")
        status, _ = box.select(f'"{folder}"', readonly=True)
        if status != "OK":
            raise RuntimeError("не открылась папка IMAP")
        _, data = box.uid("search", None, f'(FROM "{sender}" SINCE {date})')
        out = []
        for uid in data[0].split()[-50:]:
            _, parts = box.uid("fetch", uid, "(BODY.PEEK[])")
            out.extend(p[1] for p in parts if isinstance(p, tuple))
        return out
    finally:
        box.logout()


class LinkedInSource:
    name = "linkedin"

    def __init__(
        self, config: dict[str, Any], fetch_mail: Callable | None = None
    ) -> None:
        self._cfg = (config or {}).get("sources", {}).get("linkedin", {})
        self._fetch = fetch_mail or _fetch_mail
        self._depth = int((config or {}).get("first_pass", {}).get("depth_days", 14))
        self.requests = 0
        self.known: Callable[[str], bool] = lambda _id: False

    @property
    def capabilities(self) -> Capabilities:
        return Capabilities(can_scan=True, can_search=False, can_apply=False)

    async def connect(self) -> None:
        return None

    async def close(self) -> None:
        return None

    async def iter_dialogs(self, include_archived: bool = True) -> AsyncIterator[Dialog]:
        yield Dialog(source=self.name, id=self.name, title="LinkedIn Job Alerts",
                     kind=DialogKind.channel)

    async def search(self, query: str) -> AsyncIterator[RawMessage]:  # pragma: no cover
        raise NotImplementedError("поиск не поддерживается")
        yield

    async def iter_new_messages(
        self, dialog: Dialog, cursor: str | None, *, since: datetime | None = None
    ) -> AsyncIterator[RawMessage]:
        since = since or datetime.now(UTC) - timedelta(days=self._depth)
        self.requests += 1
        for raw in await asyncio.to_thread(self._fetch, self._cfg, since):
            mail = email.message_from_bytes(raw)
            try:
                date = parsedate_to_datetime(mail["Date"])
            except (TypeError, ValueError):
                date = datetime.now(UTC)
            try:
                jobs = parse_alert(mail)
            except Exception as e:  # noqa: BLE001 — одно странное письмо не роняет остальные
                log.warning("linkedin: письмо не разобрано: %s", type(e).__name__)
                continue
            for job in jobs:
                if self.known(job["id"]):
                    continue
                company = job["about"].split("\n")[0].split("·")[0].strip() or None
                yield RawMessage(
                    source=self.name, dialog_id=self.name, message_id=job["id"], date=date,
                    title=job["title"], company=company,
                    text=f"{job['title']}\n{job['about']}",
                    link=f"https://www.linkedin.com/jobs/view/{job['id']}/", needs_click=True)
