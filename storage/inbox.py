"""Инбокс вакансий и состояние сбора. Та же SQLite-база, что у курсоров и seen.

Миграция только добавляет таблицы items и runs; cursors и seen остаются как есть.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

from digest.dedup import _normalize
from storage.store import DB_PATH, Store

SCHEMA_VERSION = 1
STATUSES = {
    "new": "новая",
    "in_progress": "в работе",
    "applied": "отклик",
    "skipped": "пропущена",
    "filtered": "отсеяна",
}
_FIELDS = (
    "source", "external_id", "dialog_id", "dialog_title", "title", "company", "text", "link",
    "contacts", "salary", "published_at", "found_at", "status", "reason", "norm", "needs_click",
)


def parse_status(value: str) -> str:
    """Принять код (new) или русское название (новая)."""
    value = (value or "").strip().lower()
    for code, label in STATUSES.items():
        if value in (code, label):
            return code
    raise ValueError(f"неизвестный статус: {value!r}; есть: {', '.join(STATUSES)}")


def now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


class Inbox:
    def __init__(self, db_path: Path | None = None, *, readonly: bool = False) -> None:
        self.path = Path(db_path) if db_path is not None else DB_PATH
        self.readonly = readonly
        if not readonly:
            Store(self.path)  # cursors и seen
            self._migrate()

    @contextmanager
    def _db(self) -> Iterator[sqlite3.Connection]:
        if self.readonly:
            con = sqlite3.connect(f"{self.path.resolve().as_uri()}?mode=ro", uri=True, timeout=30)
        else:
            con = sqlite3.connect(self.path, timeout=30)
        con.row_factory = sqlite3.Row
        try:
            with con:
                yield con
        finally:
            con.close()

    def _migrate(self) -> None:
        with self._db() as c:
            c.execute("PRAGMA journal_mode=WAL")
            if c.execute("PRAGMA user_version").fetchone()[0] >= SCHEMA_VERSION:
                return
            c.execute(
                "CREATE TABLE IF NOT EXISTS items (id INTEGER PRIMARY KEY, "
                "source TEXT NOT NULL, external_id TEXT NOT NULL, dialog_id TEXT, "
                "dialog_title TEXT, title TEXT, company TEXT, text TEXT, link TEXT, "
                "contacts TEXT, salary TEXT, published_at TEXT, found_at TEXT, "
                "status TEXT NOT NULL, reason TEXT, norm TEXT, needs_click INTEGER DEFAULT 0, "
                "UNIQUE(source, external_id))"
            )
            c.execute("CREATE INDEX IF NOT EXISTS items_status ON items(status, found_at)")
            c.execute(
                "CREATE TABLE IF NOT EXISTS runs (source TEXT PRIMARY KEY, started_at TEXT, "
                "finished_at TEXT, ok INTEGER, error TEXT, stats TEXT, retry_after TEXT)"
            )
            c.execute(f"PRAGMA user_version={SCHEMA_VERSION}")

    # --- курсоры и дедуп (чтение) ---

    def cursor(self, source: str, dialog_id: str) -> str | None:
        if self.readonly and not self.path.exists():
            return None
        with self._db() as c:
            row = c.execute("SELECT cursor FROM cursors WHERE source=? AND dialog_id=?",
                            (source, dialog_id)).fetchone()
        return row[0] if row else None

    def known(self, source: str, external_id: str) -> bool:
        if self.readonly:
            return False
        with self._db() as c:
            return c.execute("SELECT 1 FROM items WHERE source=? AND external_id=?",
                             (source, external_id)).fetchone() is not None

    def seen(self, source: str, dialog_id: str, message_id: str) -> bool:
        if self.readonly and not self.path.exists():
            return False
        with self._db() as c:
            return c.execute("SELECT 1 FROM seen WHERE source=? AND dialog_id=? AND message_id=?",
                             (source, dialog_id, message_id)).fetchone() is not None

    # --- запись ---

    def commit(
        self,
        source: str,
        dialog_id: str,
        items: list[dict[str, Any]],
        seen_ids: list[str],
        cursor: str | None,
        *,
        similarity: float = 0.85,
    ) -> list[dict[str, Any]]:
        """Одной транзакцией: вакансии, seen и курсор. Возвращает добавленные новые.

        Курсор двигается только вместе с записью сообщений: обрыв ничего не теряет.
        Уже известная пара (source, external_id) не трогается, статус не сбрасывается.
        """
        added: list[dict[str, Any]] = []
        with self._db() as c:
            since = (datetime.now(UTC) - timedelta(days=30)).isoformat()
            recent = [tuple(r) for r in c.execute(
                "SELECT id, norm, title, company, source FROM items "
                "WHERE status!='filtered' AND found_at>=?", (since,))]
            for raw in items:
                item = {**{f: None for f in _FIELDS}, **raw}
                item["source"] = source
                item["found_at"] = now_iso()
                item["contacts"] = json.dumps(item["contacts"] or [], ensure_ascii=False)
                item["norm"] = _normalize(item["text"] or "")[:600]
                item["status"] = item["status"] or "new"
                if item["status"] == "new":
                    twin = _twin(item, recent, similarity)
                    if twin:
                        item["status"], item["reason"] = "filtered", f"дубль #{twin}"
                cur = c.execute(
                    f"INSERT OR IGNORE INTO items ({', '.join(_FIELDS)}) "
                    f"VALUES ({', '.join('?' * len(_FIELDS))})",
                    [item[f] for f in _FIELDS])
                if cur.rowcount and item["status"] == "new":
                    recent.append((cur.lastrowid, item["norm"], item["title"], item["company"],
                                   source))
                    added.append({**raw, "id": cur.lastrowid})
            c.executemany(
                "INSERT OR IGNORE INTO seen (source, dialog_id, message_id) VALUES (?, ?, ?)",
                [(source, dialog_id, m) for m in seen_ids])
            if cursor is not None:
                c.execute(
                    "INSERT INTO cursors (source, dialog_id, cursor) VALUES (?, ?, ?) "
                    "ON CONFLICT(source, dialog_id) DO UPDATE SET cursor=excluded.cursor",
                    (source, dialog_id, cursor))
        return added

    def set_status(self, item_id: int, status: str, reason: str | None = None) -> bool:
        with self._db() as c:
            cur = c.execute("UPDATE items SET status=?, reason=COALESCE(?, reason) WHERE id=?",
                            (parse_status(status), reason, item_id))
        return cur.rowcount > 0

    def prune(self, keep_filtered_days: int) -> None:
        """Удалить только старые отсеянные."""
        border = (datetime.now(UTC) - timedelta(days=keep_filtered_days)).isoformat()
        with self._db() as c:
            c.execute("DELETE FROM items WHERE status='filtered' AND found_at<?", (border,))

    # --- чтение инбокса ---

    def list(self, status: str | None = "new", limit: int = 100) -> list[dict[str, Any]]:
        sql, args = "SELECT * FROM items", []
        if status and status != "all":
            sql, args = sql + " WHERE status=?", [parse_status(status)]
        sql += " ORDER BY found_at DESC, id DESC LIMIT ?"
        with self._db() as c:
            return [_row(r) for r in c.execute(sql, [*args, max(1, min(limit, 1000))])]

    def get(self, item_id: int) -> dict[str, Any] | None:
        with self._db() as c:
            row = c.execute("SELECT * FROM items WHERE id=?", (item_id,)).fetchone()
        return _row(row) if row else None

    def counts(self) -> dict[str, int]:
        with self._db() as c:
            found = dict(c.execute("SELECT status, COUNT(*) FROM items GROUP BY status"))
        return {code: found.get(code, 0) for code in STATUSES}

    # --- состояние сбора ---

    def run(self, source: str) -> dict[str, Any]:
        if self.readonly:
            return {}
        with self._db() as c:
            row = c.execute("SELECT * FROM runs WHERE source=?", (source,)).fetchone()
        return dict(row) if row else {}

    def runs(self) -> list[dict[str, Any]]:
        with self._db() as c:
            rows = [dict(r) for r in c.execute("SELECT * FROM runs ORDER BY source")]
        for r in rows:
            r["stats"] = json.loads(r["stats"] or "{}")
        return rows

    def save_run(self, source: str, *, started_at: str, ok: bool, error: str | None,
                 stats: dict[str, Any], retry_after: str | None = None) -> None:
        with self._db() as c:
            c.execute(
                "INSERT OR REPLACE INTO runs VALUES (?, ?, ?, ?, ?, ?, ?)",
                (source, started_at, now_iso(), int(ok), error,
                 json.dumps(stats, ensure_ascii=False), retry_after))


def _row(row: sqlite3.Row) -> dict[str, Any]:
    item = dict(row)
    item.pop("norm", None)
    item["contacts"] = json.loads(item["contacts"] or "[]")
    item["needs_click"] = bool(item["needs_click"])
    return item


def _twin(item: dict[str, Any], recent: list[tuple], threshold: float) -> int | None:
    """id похожей вакансии: близкий текст или та же пара «название + компания» из другого места."""
    key = (_normalize(item["title"] or ""), _normalize(item["company"] or ""))
    matcher = SequenceMatcher(None, autojunk=False)
    matcher.set_seq2(item["norm"])
    for other_id, norm, title, company, source in recent:
        if all(key) and source != item["source"] and key == (
                _normalize(title or ""), _normalize(company or "")):
            return other_id
        if not norm or not item["norm"]:
            continue
        matcher.set_seq1(norm)
        if (matcher.real_quick_ratio() >= threshold and matcher.quick_ratio() >= threshold
                and matcher.ratio() >= threshold):
            return other_id
    return None
