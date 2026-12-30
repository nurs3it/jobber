"""Сборщик: источники → предфильтр → инбокс. Без LLM.

Один проход Telegram — это список диалогов (около 10 запросов на тысячу чатов) плюс только
те чаты, где появилось новое. Курсор двигается в одной транзакции с записью вакансий.
"""

from __future__ import annotations

import asyncio
import fcntl
import logging
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from logging.handlers import RotatingFileHandler
from typing import Any

from core.config import load_config, load_secrets
from core.models import Dialog, DialogKind, RawMessage
from core.paths import data_dir
from matching.extract import company_of, contacts_of, salary_of, title_of
from matching.prefilter import evaluate, half_match
from registry import build_sources
from storage.inbox import Inbox, now_iso

log = logging.getLogger("jobber")
MAX_TEXT = 20_000
BATCH = 100  # после скольких новых сообщений чата сохранять курсор


class Busy(RuntimeError):
    """Другой процесс уже работает с сессией Telegram и базой."""


@contextmanager
def lock() -> Iterator[None]:
    """Один замок на всех, кто открывает сессию: расписание, «Запустить сейчас», MCP, вход."""
    path = data_dir("storage", "collect.lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise Busy("сбор уже идёт (другой запуск держит замок)") from None
        yield


def setup_logging(config: dict[str, Any]) -> None:
    if log.handlers:
        return
    cfg = config.get("logging", {})
    path = data_dir("logs", "collector.log")
    path.parent.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(
        path, maxBytes=int(cfg.get("rotate_max_bytes", 1_048_576)),
        backupCount=int(cfg.get("rotate_backups", 5)), encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    log.addHandler(handler)
    log.setLevel(str(cfg.get("level", "INFO")).upper())


def enabled_sources(config: dict[str, Any]) -> list[str]:
    return [name for name, cfg in config.get("sources", {}).items()
            if cfg.get("enabled") and name != "webboards"]


def is_due(config: dict[str, Any], run: dict[str, Any], name: str, now: datetime) -> bool:
    if not run.get("started_at"):
        return True
    minutes = float(config.get("sources", {}).get(name, {}).get("interval_minutes", 60))
    elapsed = now - datetime.fromisoformat(run["started_at"])
    return elapsed >= timedelta(minutes=minutes, seconds=-10)  # допуск на дрожание тика


def waiting(run: dict[str, Any], now: datetime) -> str | None:
    until = run.get("retry_after")
    return until if until and datetime.fromisoformat(until) > now else None


async def collect(
    config: dict[str, Any] | None = None,
    *,
    only: str | None = None,
    due: bool = False,
    dry_run: bool = False,
    sources: list[Any] | None = None,
    inbox: Inbox | None = None,
    since: datetime | None = None,
    include_archived: bool | None = None,
) -> dict[str, Any]:
    """Один проход. Ошибка одного источника не останавливает остальные.

    dry_run ничего не пишет в базу: замер скорости и проверка фильтра.
    """
    config = config or load_config()
    setup_logging(config)
    started = time.monotonic()
    result: dict[str, Any] = {"sources": {}, "new": [], "dry_run": dry_run}
    if due and not config.get("schedule", {}).get("enabled", True):
        result["skipped"] = "расписание выключено в настройках"
        return result

    try:
        with lock():
            inbox = inbox or Inbox(readonly=dry_run)
            now = datetime.now(UTC)
            wanted = [only] if only else enabled_sources(config)
            names = []
            for name in wanted:
                run = inbox.run(name)
                if due and not is_due(config, run, name, now):
                    continue
                until = waiting(run, now)
                if until:
                    result["sources"][name] = {"ok": False, "error": f"пауза до {until}"}
                    continue
                names.append(name)
            if sources is None and names:
                sources = _build(config, names)
            for source in sources or []:
                if source.name in names:
                    result["sources"][source.name] = await _run_source(
                        config, source, inbox, result["new"], dry_run,
                        since=since, include_archived=include_archived)
            if not dry_run:
                inbox.prune(int(config.get("inbox", {}).get("keep_filtered_days", 14)))
    except Busy as e:
        result["busy"] = str(e)
    result["seconds"] = round(time.monotonic() - started, 2)
    return result


def _build(config: dict[str, Any], names: list[str]) -> list[Any]:
    picked = {n: {**config.get("sources", {}).get(n, {}), "enabled": True} for n in names}
    return build_sources({**config, "sources": picked}, load_secrets())


async def _run_source(
    config: dict[str, Any], source: Any, inbox: Inbox, new: list[dict], dry_run: bool,
    *, since: datetime | None, include_archived: bool | None,
) -> dict[str, Any]:
    started_at, clock = now_iso(), time.monotonic()
    stats = {"dialogs": 0, "opened": 0, "messages": 0, "new": 0, "filtered": 0, "errors": 0}
    error = retry_after = None
    try:
        await source.connect()
        try:
            await _scan(config, source, inbox, new, stats, dry_run, since, include_archived)
        finally:
            stats["requests"] = getattr(source, "requests", 0)
            await source.close()
    except asyncio.CancelledError:
        raise
    except Exception as e:  # noqa: BLE001 — сбой одного источника не роняет остальные
        error = f"{type(e).__name__}: {e}"[:300]
        seconds = getattr(e, "seconds", None)
        if "Flood" in type(e).__name__ and seconds:
            retry_after = (datetime.now(UTC) + timedelta(seconds=seconds)).isoformat()
        log.error("%s: %s", source.name, error)
    stats["seconds"] = round(time.monotonic() - clock, 2)
    if error is None and stats["errors"]:
        error = f"не открылись чаты: {stats['errors']}"
    ok = error is None or (stats["errors"] and stats["errors"] < stats["opened"])
    if not dry_run:
        inbox.save_run(source.name, started_at=started_at, ok=bool(ok), error=error,
                       stats=stats, retry_after=retry_after)
    log.info("%s: %s", source.name, stats)
    return {"ok": bool(ok), "error": error, **stats}


async def _scan(
    config: dict[str, Any], source: Any, inbox: Inbox, new: list[dict], stats: dict[str, int],
    dry_run: bool, since: datetime | None, include_archived: bool | None,
) -> None:
    name = source.name
    cfg = config.get("sources", {}).get(name, {})
    board = name != "telegram"
    exclude = {str(x).lstrip("@").lower() for x in cfg.get("exclude_dialogs") or []}
    # На доске компании вакансия открыта, пока висит, поэтому глубину можно задать источнику.
    depth = int(cfg.get("depth_days") or config.get("first_pass", {}).get("depth_days", 14))
    first_since = since or datetime.now(UTC) - timedelta(days=depth)
    if include_archived is None:
        include_archived = bool(cfg.get("include_archived", True))
    if board:
        source.known = lambda external_id: inbox.known(name, external_id)

    async for dialog in source.iter_dialogs(include_archived=include_archived):
        stats["dialogs"] += 1
        keys = {dialog.id.lower(), (dialog.username or "").lower(), dialog.title.lower()}
        if exclude & keys:
            continue
        if dialog.kind == DialogKind.private and not cfg.get("include_private", False):
            continue
        cursor = None if board else inbox.cursor(name, dialog.id)
        if not board and dialog.top_id:
            if cursor and int(dialog.top_id) <= int(cursor):
                continue  # ничего нового — чат не открываем
            if not cursor and dialog.last_date and dialog.last_date < first_since:
                if not dry_run:  # тихий чат: запомнить и не открывать каждый раз
                    inbox.commit(name, dialog.id, [], [], dialog.top_id)
                continue
        stats["opened"] += 1
        try:
            await _scan_dialog(config, source, inbox, new, stats, dry_run, dialog, cursor,
                               first_since)
        except Exception as e:  # noqa: BLE001
            if board or "Flood" in type(e).__name__ or isinstance(e, (ConnectionError, OSError)):
                raise
            stats["errors"] += 1  # курсор не двигали — повторим в следующий раз
            log.warning("%s: чат %s: %s", name, dialog.id, type(e).__name__)


async def _scan_dialog(
    config: dict[str, Any], source: Any, inbox: Inbox, new: list[dict], stats: dict[str, int],
    dry_run: bool, dialog: Dialog, cursor: str | None, first_since: datetime,
) -> None:
    """С курсором сообщения идут от старых к новым и сохраняются порциями; без курсора это
    первый проход (от новых к старым до границы по дате), курсор пишется только целиком."""
    name = source.name
    board = name != "telegram"
    similarity = float(config.get("digest", {}).get("dedup_similarity", 0.85))
    items: list[dict] = []
    seen: list[str] = []
    top = int(cursor) if cursor else 0

    def flush(new_cursor: str | None) -> None:
        if dry_run:
            fresh = [i for i in items if i.get("status") != "filtered"]
        else:
            fresh = inbox.commit(name, dialog.id, items, seen, new_cursor, similarity=similarity)
        stats["new"] += len(fresh)
        new.extend(fresh)
        items.clear()
        seen.clear()

    since = None if cursor else first_since
    async for msg in source.iter_new_messages(dialog, cursor, since=since):
        stats["messages"] += 1
        if not board:
            top = max(top, int(msg.message_id))
        external_id = msg.message_id if board else f"{dialog.id}:{msg.message_id}"
        if board and msg.date < first_since:
            continue
        if not inbox.seen(name, dialog.id, msg.message_id):
            seen.append(msg.message_id)
            item = _to_item(config, msg, dialog, external_id, board)
            if item:
                stats["filtered"] += item["status"] == "filtered"
                items.append(item)
        if cursor and len(seen) >= BATCH:
            flush(str(top))
        if cursor and dialog.top_id and top >= int(dialog.top_id):
            break  # дошли до конца: не тратить запрос на пустую страницу
    if not board:
        top = max(top, int(dialog.top_id or 0))
    flush(str(top) if top else None)


def _to_item(
    config: dict[str, Any], msg: RawMessage, dialog: Dialog, external_id: str, board: bool
) -> dict[str, Any] | None:
    # Текст чужой: регулярки извлечения квадратичны на длинных «словах», поэтому режем заранее.
    msg.text = msg.text[:MAX_TEXT]
    ok, reason = evaluate(msg, config, job_board=board)
    # Обычную болтовню (ни роли, ни признака найма) не храним вовсе.
    if not ok and not board and not half_match(msg, config, reason):
        return None
    return {
        "external_id": external_id,
        "dialog_id": dialog.id,
        "dialog_title": dialog.title,
        "title": msg.title or title_of(msg.text),
        "company": msg.company or company_of(msg.text),
        "text": msg.text[: 8000 if ok else 1000],
        "link": msg.link,
        "contacts": contacts_of(msg.text, msg.urls),
        "salary": msg.salary or salary_of(msg.text),
        "published_at": msg.date.isoformat(),
        "status": "new" if ok else "filtered",
        "reason": reason or None,
        "needs_click": int(msg.needs_click),
        "sender": msg.sender,  # в базу не пишутся, нужны ответу scan_candidates
        "message_id": msg.message_id,
        "archived": dialog.archived,
    }


def run_sync(**kwargs: Any) -> dict[str, Any]:
    return asyncio.run(collect(**kwargs))

