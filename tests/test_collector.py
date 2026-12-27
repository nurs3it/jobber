"""Инкрементальный обход: фейковый backend Telegram, временный JOBBER_HOME."""

from __future__ import annotations

import asyncio
import hashlib
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from core.config import load_config
from service import collector
from sources.telegram.source import TelegramSource
from storage.inbox import Inbox

NOW = datetime.now(UTC)
VACANCY = "Ищем Frontend разработчика, React. Вариант №{}: писать @hr_person"


def dialog(id, top, *, title="Jobs", user=False, archived=False, days=0):
    return SimpleNamespace(
        id=id, name=title, title=f"{title}{id}", is_user=user, is_group=False,
        is_channel=not user, archived=archived, date=NOW - timedelta(days=days),
        dialog=SimpleNamespace(top_message=top),
        entity=SimpleNamespace(username=None, megagroup=False))


def message(id, text=None, days=0):
    # тексты разные, чтобы их не склеил нечёткий дедуп
    words = " ".join(hashlib.md5(f"{id}:{n}".encode()).hexdigest()[:8] for n in range(30))
    return SimpleNamespace(id=id, date=NOW - timedelta(days=days), sender=None,
                           message=text if text is not None else f"{VACANCY.format(id)} {words}")


class FloodWaitError(Exception):
    seconds = 900


class Backend:
    def __init__(self, dialogs, messages, fail=None):
        self.dialogs, self.messages = dialogs, messages
        self.opened: list[int] = []
        self.fail = fail or {}  # dialog_id -> (после скольких сообщений, исключение)
        self.requests = 0

    async def connect(self):
        pass

    async def close(self):
        pass

    async def iter_dialogs(self, include_archived):
        for d in self.dialogs:
            if include_archived or not d.archived:
                yield d

    async def iter_messages(self, dialog_id, min_id):
        self.opened.append(dialog_id)
        msgs = sorted(self.messages.get(dialog_id, []), key=lambda m: m.id)
        msgs = [m for m in msgs if m.id > min_id] if min_id is not None else msgs[::-1]
        for n, m in enumerate(msgs):
            if dialog_id in self.fail and n == self.fail[dialog_id][0]:
                raise self.fail[dialog_id][1]
            yield m


@pytest.fixture
def config():
    cfg = load_config()
    cfg["filters"]["roles"] = ["Frontend", "React"]
    return cfg


def run(config, backend, inbox, **kwargs):
    source = TelegramSource(config, backend=backend, sleeper=lambda s: None)
    result = asyncio.run(collector.collect(
        config, only="telegram", sources=[source], inbox=inbox, **kwargs))
    return result, result["sources"].get("telegram", {})


def test_unchanged_dialogs_are_not_opened(config, tmp_path):
    inbox = Inbox(tmp_path / "db")
    dialogs = [dialog(-1001, 11), dialog(-1002, 20), dialog(-1003, 5, days=60)]
    messages = {-1001: [message(10), message(11)], -1002: [message(20)],
                -1003: [message(5, days=60)]}
    backend = Backend(dialogs, messages)
    result, stats = run(config, backend, inbox)
    assert sorted(backend.opened) == [-1002, -1001]  # давно молчащий чат не открыт
    assert stats["new"] == 3 and len(result["new"]) == 3
    assert inbox.cursor("telegram", "-1003") == "5"

    again = Backend(dialogs, messages)
    _, stats = run(config, again, inbox)
    assert again.opened == [] and stats["opened"] == 0

    dialogs[1] = dialog(-1002, 21)
    messages[-1002].append(message(21))
    third = Backend(dialogs, messages)
    result, stats = run(config, third, inbox)
    assert third.opened == [-1002] and [i["message_id"] for i in result["new"]] == ["21"]


def test_interrupted_run_loses_nothing(config, tmp_path, monkeypatch):
    monkeypatch.setattr(collector, "BATCH", 2)
    inbox = Inbox(tmp_path / "db")
    inbox.commit("telegram", "-1001", [], [], "1")
    messages = {-1001: [message(i) for i in range(2, 8)]}
    broken = Backend([dialog(-1001, 7)], messages, fail={-1001: (3, ConnectionError("обрыв"))})
    _, stats = run(config, broken, inbox)
    assert stats["ok"] is False and "ConnectionError" in stats["error"]
    assert inbox.cursor("telegram", "-1001") == "3"  # сохранена только записанная порция

    run(config, Backend([dialog(-1001, 7)], messages), inbox)
    assert sorted(i["external_id"] for i in inbox.list("all")) == [
        f"-1001:{i}" for i in range(2, 8)]
    assert inbox.cursor("telegram", "-1001") == "7"


def test_interrupted_first_pass_keeps_cursor_empty(config, tmp_path):
    inbox = Inbox(tmp_path / "db")
    messages = {-1001: [message(1), message(2)]}
    run(config, Backend([dialog(-1001, 2)], messages, fail={-1001: (1, OSError())}), inbox)
    assert inbox.cursor("telegram", "-1001") is None
    run(config, Backend([dialog(-1001, 2)], messages), inbox)
    assert len(inbox.list("all")) == 2


def test_floodwait_pauses_source(config, tmp_path):
    inbox = Inbox(tmp_path / "db")
    backend = Backend([dialog(-1001, 1)], {-1001: [message(1)]},
                      fail={-1001: (0, FloodWaitError())})
    _, stats = run(config, backend, inbox)
    assert "FloodWaitError" in stats["error"]
    assert inbox.run("telegram")["retry_after"] and inbox.cursor("telegram", "-1001") is None

    after = Backend([dialog(-1001, 1)], {-1001: [message(1)]})
    _, stats = run(config, after, inbox)
    assert "пауза" in stats["error"] and after.opened == []


def test_one_broken_dialog_does_not_stop_others(config, tmp_path):
    inbox = Inbox(tmp_path / "db")
    backend = Backend([dialog(-1001, 1), dialog(-1002, 2)],
                      {-1001: [message(1)], -1002: [message(2)]},
                      fail={-1001: (0, ValueError("нет доступа"))})
    _, stats = run(config, backend, inbox)
    assert stats["ok"] and stats["errors"] == 1 and stats["new"] == 1


def test_private_chats_are_not_read_by_default(config, tmp_path):
    inbox = Inbox(tmp_path / "db")
    backend = Backend([dialog(42, 1, user=True)], {42: [message(1)]})
    run(config, backend, inbox)
    assert backend.opened == [] and inbox.cursor("telegram", "42") is None
    config["sources"]["telegram"]["include_private"] = True
    run(config, backend, inbox)
    assert backend.opened == [42]


def test_dry_run_writes_nothing(config, tmp_path):
    inbox_path = tmp_path / "db"
    Inbox(inbox_path)
    result, stats = run(config, Backend([dialog(-1001, 1)], {-1001: [message(1)]}),
                        Inbox(inbox_path, readonly=True), dry_run=True)
    assert stats["opened"] == 1 and stats["new"] == 1
    assert Inbox(inbox_path).list("all") == []
    assert Inbox(inbox_path).cursor("telegram", "-1001") is None


def test_rejected_are_kept_with_reason_and_chatter_is_not(config, tmp_path):
    inbox = Inbox(tmp_path / "db")
    messages = {-1001: [message(1, "Ищем бухгалтера в команду"),
                        message(2, "Обсуждаем React на выходных"),
                        message(3, "Всем привет")]}
    _, stats = run(config, Backend([dialog(-1001, 3)], messages), inbox)
    reasons = {i["external_id"]: i["reason"] for i in inbox.list("filtered")}
    assert reasons == {"-1001:1": "нет роли или стека", "-1001:2": "нет признака найма"}
    assert stats["filtered"] == 2 and stats["new"] == 0


def test_second_run_is_refused_while_locked(config, tmp_path):
    with collector.lock():
        result = asyncio.run(collector.collect(config, sources=[], inbox=Inbox(tmp_path / "db")))
    assert "busy" in result


def test_due_respects_interval(config):
    run_state = {"started_at": (NOW - timedelta(minutes=2)).isoformat()}
    assert not collector.is_due(config, run_state, "telegram", NOW)
    assert collector.is_due(config, run_state, "telegram", NOW + timedelta(minutes=3))
    assert collector.is_due(config, {}, "habr", NOW)


def test_huge_message_is_cut_before_parsing(config, tmp_path):
    inbox = Inbox(tmp_path / "db")
    text = "Ищем React " + "1" * 2_000_000
    _, stats = run(config, Backend([dialog(-1001, 1)], {-1001: [message(1, text)]}), inbox)
    assert stats["ok"] and len(inbox.list("new")[0]["text"]) == 8000
