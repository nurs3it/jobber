"""Защита и основные действия админки. Все пути — во временном JOBBER_HOME из conftest."""

from __future__ import annotations

import pytest
from starlette.testclient import TestClient

from core.config import load_config
from core.paths import jobber_home
from core.profile import DEFAULT_CV_PATH
from service.admin import create_app
from storage.inbox import Inbox

BASE = "http://127.0.0.1:8765"
ORIGIN = {"origin": BASE}


@pytest.fixture
def client():
    app = create_app("test-token")
    test = TestClient(app, base_url=BASE, follow_redirects=False)
    test.cookies.set("jobber_8765", "test-token")
    test.cookies.set("jobber_9999", "test-token")
    test.csrf = app.state.csrf
    return test


@pytest.fixture(autouse=True)
def clean_home():
    for name in ("config.yaml", "config.yaml.bak", ".env"):
        (jobber_home() / name).unlink(missing_ok=True)
    yield
    for name in ("config.yaml", "config.yaml.bak", ".env"):
        (jobber_home() / name).unlink(missing_ok=True)


def test_foreign_host_is_rejected(client):
    assert client.get("/", headers={"host": "evil.example"}).status_code == 400
    assert client.get("/", headers={"host": "127.0.0.1.evil.example"}).status_code == 400
    assert client.get("/", headers={"host": "localhost:9999"}).status_code == 200  # ssh -L


def test_post_needs_origin_and_csrf(client):
    data = {"csrf": client.csrf, "cv": "x"}
    assert client.post("/resume", data=data).status_code == 403
    assert client.post("/resume", data=data,
                       headers={"origin": "http://evil.example"}).status_code == 403
    assert client.post("/resume", data={"csrf": "bad", "cv": "x"},
                       headers=ORIGIN).status_code == 403
    assert client.post("/resume", data=data, headers=ORIGIN).status_code == 303
    assert DEFAULT_CV_PATH.read_text(encoding="utf-8") == "x"


def test_body_limit(client):
    response = client.post("/upload", data={"csrf": client.csrf},
                           files={"file": ("a.txt", b"x" * (7 * 1024 * 1024))}, headers=ORIGIN)
    assert response.status_code == 413


def test_upload_resume(client):
    ok = client.post("/upload", data={"csrf": client.csrf},
                     files={"file": ("cv.txt", "Опыт работы".encode())}, headers=ORIGIN)
    assert ok.status_code == 303
    assert DEFAULT_CV_PATH.read_text(encoding="utf-8") == "Опыт работы"
    bad = client.post("/upload", data={"csrf": client.csrf},
                      files={"file": ("a.exe", b"x")}, headers=ORIGIN)
    assert bad.status_code == 400


def test_vacancy_text_is_escaped_and_status_changes(client):
    Inbox().commit("habr", "habr", [{
        "external_id": "xss", "title": "<script>alert(1)</script>",
        "text": "</pre><img src=x onerror=alert(2)>", "link": "javascript:alert(3)",
        "contacts": ['https://example.test/"><script>'], "status": "new"}], [], None)
    html = client.get("/").text
    assert "<script>" not in html and "<img" not in html and 'href="javascript' not in html
    item_id = Inbox().list("new")[0]["id"]
    response = client.post("/item", headers=ORIGIN, data={
        "csrf": client.csrf, "id": item_id, "status": "skipped", "back": "new"})
    assert response.status_code == 303 and Inbox().get(item_id)["status"] == "skipped"


def test_secrets_are_write_only(client):
    client.post("/secrets", headers=ORIGIN,
                data={"csrf": client.csrf, "TG_API_HASH": "topsecretvalue"})
    html = client.get("/secrets").text
    assert "topsecretvalue" not in html and "задано" in html
    assert "topsecretvalue" in (jobber_home() / ".env").read_text(encoding="utf-8")


def _form(client):
    """Отправить страницу настроек как есть: ничего не должно измениться."""
    from service.settings import SECTIONS, get_value

    config = load_config()
    data = {"csrf": client.csrf}
    for _, fields in SECTIONS:
        for f in fields:
            value = get_value(config, f.path)
            if f.kind == "bool":
                if value:
                    data[f.path] = "on"
            elif f.kind == "lines":
                data[f.path] = "\r\n".join(map(str, value or []))
            else:
                data[f.path] = "" if value is None else str(value)
    return data


def test_settings_save_and_validate(client):
    data = _form(client)
    same = client.post("/settings", data=data, headers=ORIGIN)
    assert same.headers["location"].endswith("m=same")

    data["first_pass.depth_days"] = "7"
    data["filters.roles"] = "React\r\nVue"
    data.pop("sources.hirehi.enabled")
    assert client.post("/settings", data=data, headers=ORIGIN).status_code == 303
    config = load_config()
    assert config["first_pass"]["depth_days"] == 7
    assert config["filters"]["roles"] == ["React", "Vue"]
    assert config["sources"]["hirehi"]["enabled"] is False

    data["digest.schedule_time"] = "25:00"
    bad = client.post("/settings", data=data, headers=ORIGIN)
    assert bad.status_code == 400 and "ЧЧ:ММ" in bad.text


def test_pages_open(client):
    for path in ("/", "/state", "/settings", "/resume", "/secrets", "/?status=filtered"):
        assert client.get(path).status_code == 200, path


def test_without_token_nothing_is_served():
    test = TestClient(create_app("secret-token"), base_url=BASE, follow_redirects=False)
    for path in ("/", "/settings", "/secrets", "/resume", "/state", "/?token=wrong"):
        assert test.get(path).status_code == 403, path
    assert test.post("/run", headers=ORIGIN, data={}).status_code == 403

    first = test.get("/settings?token=secret-token&m=saved")
    assert first.status_code == 303 and first.headers["location"] == "/settings?m=saved"
    cookie = first.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie
    assert test.get("/settings").status_code == 200


def test_token_works_through_remapped_port():
    test = TestClient(create_app("t"), base_url="http://localhost:9001", follow_redirects=True)
    assert test.get("/?token=t").status_code == 200


def test_broken_url_does_not_break_inbox(client):
    Inbox().commit("habr", "habr", [{
        "external_id": "bad-url", "title": "Кривая ссылка", "text": "уникальный текст ссылки",
        "link": "http://[", "contacts": ["https://[oops", "http://[::1"], "status": "new"}],
        [], None)
    response = client.get("/")
    assert response.status_code == 200 and "Кривая ссылка" in response.text


def test_imap_host_change_requires_password(client):
    data = _form(client)
    data["sources.linkedin.imap_host"] = "imap.example.com"
    response = client.post("/settings", data=data, headers=ORIGIN)
    assert response.status_code == 400
    assert load_config()["sources"]["linkedin"]["imap_host"] == "imap.gmail.com"
    data["imap_password"] = "app-password"
    assert client.post("/settings", data=data, headers=ORIGIN).status_code == 303
    assert load_config()["sources"]["linkedin"]["imap_host"] == "imap.example.com"
