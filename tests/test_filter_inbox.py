"""Фильтр, извлечение полей, дедуп инбокса и миграция существующей базы."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime

import pytest

from core.config import load_config, save_config, update_env
from core.models import RawMessage
from matching.extract import company_of, contacts_of, salary_of, title_of
from matching.prefilter import evaluate
from storage.inbox import Inbox
from storage.store import Store


def msg(text, **extra):
    return RawMessage(source="telegram", dialog_id="1", message_id="1",
                      date=datetime.now(UTC), text=text, **extra)


@pytest.fixture
def config():
    cfg = load_config()
    cfg["filters"]["roles"] = ["Frontend", "React"]
    cfg["filters"]["excluded_companies"] = ["Acme Corp"]
    cfg["filters"]["stop_factors"] = ["1С"]
    return cfg


@pytest.mark.parametrize("text, reason", [
    ("Нужен совет, кто работает remote?", "нет роли или стека"),
    ("Нужен совет по React", "нет признака найма"),
    ("Ищем бухгалтера", "нет роли или стека"),
    ("Reaction на вакансию маркетолога", "нет роли или стека"),
    ("#резюме Frontend разработчик, ищу работу, зарплата от 200к", "резюме соискателя: #резюме"),
    ("Ищем React и 1С разработчика", "стоп-слово: 1С"),
    ("Acme Corp: ищем React", "исключённый работодатель: Acme Corp"),
    ("Ищем React разработчика, только из РФ", "гео-ограничение: только из рф"),
])
def test_rejections(config, text, reason):
    assert evaluate(msg(text), config) == (False, reason)


@pytest.mark.parametrize("text", [
    "Ищем фронтендера в команду",
    "We are looking for a Front-End engineer",
    "Вакансия: React. Обязательны автотесты и незнакомая библиотека FooBar",
])
def test_accepted(config, text):
    assert evaluate(msg(text), config) == (True, "")


def test_job_board_needs_role_in_title_only(config):
    assert evaluate(msg("описание", title="React developer"), config, job_board=True)[0]
    sales = msg("мы пишем на React", title="Sales manager")
    assert not evaluate(sales, config, job_board=True)[0]


def test_without_roles_any_hiring_passes(config):
    config["filters"]["roles"] = []
    assert evaluate(msg("Ищем бухгалтера"), config)[0]


def test_old_config_gets_new_defaults(tmp_path):
    old = tmp_path / "config.yaml"
    old.write_text("sources:\n  telegram:\n    enabled: true\nprefilter:\n"
                   "  keywords_ru: [remote]\n", encoding="utf-8")
    cfg = load_config(old)
    assert cfg["sources"]["telegram"]["include_private"] is False
    assert "вакансия" in cfg["prefilter"]["hire_signals"]


def test_save_config_keeps_comments_and_backup(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text("# мой комментарий\nfirst_pass:\n  depth_days: 14  # глубина\n",
                    encoding="utf-8")
    save_config({"first_pass.depth_days": 7, "profile.name": "Тест"}, path)
    text = path.read_text(encoding="utf-8")
    assert "# мой комментарий" in text and "# глубина" in text and "depth_days: 7" in text
    assert "depth_days: 14" in (tmp_path / "config.yaml.bak").read_text(encoding="utf-8")


def test_update_env_rejects_newline(tmp_path):
    with pytest.raises(ValueError):
        update_env({"TG_API_ID": "1\nEVIL=1"}, tmp_path / ".env")


def test_extract_fields():
    text = ("#вакансия\nSenior Frontend разработчик\nКомпания: Ромашка\n"
            "Вилка 200 000 - 300 000 ₽. Писать @some_hr или jobs@example.com,\n"
            "форма https://forms.gle/abc123")
    assert title_of(text) == "Senior Frontend разработчик"
    assert company_of(text) == "Ромашка"
    assert salary_of(text) == "200 000 - 300 000 ₽"
    assert contacts_of(text) == ["jobs@example.com", "@some_hr", "https://forms.gle/abc123"]


def item(external_id, text, **extra):
    return {"external_id": external_id, "text": text, "status": "new", **extra}


def test_dedup_exact_and_fuzzy(tmp_path):
    box = Inbox(tmp_path / "db")
    text = "Ищем React разработчика в продуктовую команду, удалённо, зарплата по итогам интервью"
    assert len(box.commit("telegram", "1", [item("1:1", text)], [], None)) == 1
    box.set_status(1, "отклик")
    assert box.commit("telegram", "1", [item("1:1", text)], [], None) == []
    assert box.get(1)["status"] == "applied"  # повторная находка статус не сбрасывает

    assert box.commit("habr", "habr", [item("9", text + " !!!")], [], None) == []
    twin = box.list("filtered")[0]
    assert twin["source"] == "habr" and twin["reason"] == "дубль #1"


def test_dedup_by_title_and_company_across_sources(tmp_path):
    box = Inbox(tmp_path / "db")
    box.commit("habr", "habr", [item("1", "один текст", title="React dev", company="Ромашка")],
               [], None)
    added = box.commit("hirehi", "hirehi", [item(
        "2", "совсем другое описание той же позиции", title="React Dev", company="ромашка")],
        [], None)
    assert added == []


def test_migration_keeps_cursors_and_seen(tmp_path):
    path = tmp_path / "jobber.db"
    con = sqlite3.connect(path)
    con.executescript(
        "CREATE TABLE cursors (source TEXT, dialog_id TEXT, cursor TEXT,"
        " PRIMARY KEY (source, dialog_id));"
        "CREATE TABLE seen (source TEXT, dialog_id TEXT, message_id TEXT,"
        " PRIMARY KEY (source, dialog_id, message_id));"
        "INSERT INTO cursors VALUES ('telegram','1','50');"
        "INSERT INTO seen VALUES ('telegram','1','50');")
    con.commit()
    con.close()
    box = Inbox(path)
    Inbox(path)  # повторная миграция безвредна
    assert box.cursor("telegram", "1") == "50" and box.seen("telegram", "1", "50")
    box.commit("telegram", "1", [item("1:51", "текст")], ["51"], "51")
    Store(path).reset()
    assert box.cursor("telegram", "1") is None and len(box.list("all")) == 1


def test_prune_removes_only_old_filtered(tmp_path):
    box = Inbox(tmp_path / "db")
    box.commit("habr", "habr", [item("1", "а"), item("2", "б", status="filtered")], [], None)
    box.prune(-1)
    assert [i["external_id"] for i in box.list("all")] == ["1"]
