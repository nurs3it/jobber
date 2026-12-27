"""Локальная админка: настройки, резюме, секреты, инбокс и состояние сбора.

Слушает только 127.0.0.1; с другого Mac — через ``ssh -L 8765:127.0.0.1:8765 mac2``.
Защита: другие пользователи и сервисы этого Mac тоже видят 127.0.0.1, поэтому токен запуска
одноразовый и меняется на отдельную cookie сессии. Cookie не различают порты, так что она
выдаётся на случайный путь: сервис на соседнем порту этого пути не знает и cookie не получит.
Плюс проверка Host и Origin, CSRF-токен, лимит тела, экранирование чужого текста.
"""

from __future__ import annotations

import hmac
import os
import secrets
import subprocess
import sys
import tempfile
from html import escape
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlsplit

import uvicorn
from dotenv import dotenv_values
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, PlainTextResponse, RedirectResponse
from starlette.routing import Route

from core.config import load_config, save_config, update_env
from core.paths import PACKAGE_ROOT, data_dir, env_path
from core.profile import DEFAULT_CV_PATH
from ingest.cv_import import extract_text, write_cv_markdown
from service import collector, launchd
from service.settings import SECTIONS, Field, changes, get_value
from storage.inbox import STATUSES, Inbox

MAX_BODY = 6 * 1024 * 1024
MAX_UPLOAD = 5 * 1024 * 1024
LOOPBACK = {"127.0.0.1", "localhost", "::1"}
SECRETS = {
    "TG_API_ID": "Telegram api_id", "TG_API_HASH": "Telegram api_hash",
    "TG_PHONE": "телефон Telegram", "ANTHROPIC_API_KEY": "ключ Anthropic",
    "LINKEDIN_IMAP_USER": "почта для Job Alerts",
    "LINKEDIN_IMAP_PASSWORD": "пароль приложения почты",
}
MESSAGES = {"saved": "Сохранено.", "same": "Изменений нет.", "started": "Сбор запущен.",
            "busy": "Сбор уже идёт.", "status": "Статус изменён.",
            "uploaded": "Резюме загружено. Прежняя версия в cv.md.bak."}
PAGES = (("", "Вакансии"), ("state", "Сбор"), ("settings", "Настройки"),
         ("resume", "Резюме"), ("secrets", "Секреты"))
_children: list[subprocess.Popen] = []


class Guard:
    """ASGI-прослойка: локальный Host, вход по токену, свой Origin на запись, лимит тела.

    Приложение видит обычные пути («/settings»), браузер — «/<area>/settings».
    """

    def __init__(self, app: Any, token: str) -> None:
        self.app = app
        self.token: str | None = token  # None после первого входа
        self.area = secrets.token_urlsafe(16)
        self.session = secrets.token_urlsafe(32)

    async def __call__(self, scope: dict, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers = {k.decode("latin-1"): v.decode("latin-1") for k, v in scope["headers"]}
        host = headers.get("host", "")
        try:
            hostname = urlsplit(f"//{host}").hostname
        except ValueError:
            hostname = None
        if hostname not in LOOPBACK:
            return await PlainTextResponse("чужой Host", 400)(scope, receive, send)
        denied = self._authorize(scope, headers)
        if denied:
            return await denied(scope, receive, send)
        path = scope["path"][len(self.area) + 1:]
        scope = {**scope, "path": path, "raw_path": path.encode()}
        if scope["method"] not in ("GET", "HEAD"):
            if headers.get("origin") != f"http://{host}":
                return await PlainTextResponse("чужой Origin", 403)(scope, receive, send)
            length = headers.get("content-length", "")
            if not length.isdigit() or int(length) > MAX_BODY:
                return await PlainTextResponse("слишком большой запрос", 413)(scope, receive, send)

        async def send_secure(message: dict) -> None:
            if message["type"] == "http.response.start":
                message["headers"] = [*message["headers"], *(
                    (k.encode(), v.encode()) for k, v in (
                        ("content-security-policy",
                         "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; "
                         "frame-ancestors 'none'; base-uri 'none'"),
                        ("x-content-type-options", "nosniff"),
                        ("referrer-policy", "same-origin"),
                        ("cache-control", "no-store"),
                    ))]
            await send(message)

        await self.app(scope, receive, send_secure)

    def _authorize(self, scope: dict, headers: dict[str, str]) -> Any:
        """Ответ, если пускать нельзя. Одноразовый ?token= меняется на cookie сессии."""
        query = dict(parse_qsl(scope.get("query_string", b"").decode("latin-1")))
        given = query.get("token")
        if given is not None and scope["method"] == "GET" and self.token \
                and _same(given, self.token):
            self.token = None
            response = RedirectResponse(f"/{self.area}/", status_code=303)
            response.set_cookie("jobber", self.session, httponly=True, samesite="strict",
                                path=f"/{self.area}/")
            response.headers["cache-control"] = "no-store"
            return response
        if scope["path"].startswith(f"/{self.area}/"):
            for part in headers.get("cookie", "").split(";"):
                key, _, value = part.strip().partition("=")
                if key == "jobber" and _same(value, self.session):
                    return None
        return PlainTextResponse(
            "Нет доступа. Ссылка с токеном, напечатанная командой jobber admin, одноразовая: "
            "перезапустите команду и откройте новую.", 403)


def _same(given: str, expected: str) -> bool:
    return hmac.compare_digest(given.encode("utf-8", "replace"), expected.encode())


# --- разметка ---

CSS = """
*{box-sizing:border-box}
body{margin:0;background:#f4f7f2;color:#17231c;font:15px/1.5 system-ui,sans-serif}
main,header{max-width:860px;margin:0 auto;padding:0 24px}
header{display:flex;flex-wrap:wrap;gap:4px 8px;align-items:center;padding-top:20px}
header b{font-size:19px;margin-right:auto}
a{color:#1d5138}
nav a,.tabs a{display:inline-block;padding:6px 12px;text-decoration:none;border-radius:6px}
nav a.on,.tabs a.on{background:#17231c;color:#f4f7f2}
main{padding-top:16px;padding-bottom:64px}
h1{font-size:24px;line-height:1.2;margin:16px 0}
h2{font-size:17px;margin:32px 0 8px}
h3{font-size:16px;margin:0 0 2px;overflow-wrap:anywhere}
article{background:#fff;border-radius:8px;padding:16px 20px;margin:12px 0}
article p{margin:4px 0;overflow-wrap:anywhere}
.dim{color:#4d5f53}
pre{white-space:pre-wrap;overflow-wrap:anywhere;font:inherit;margin:8px 0}
.row{display:grid;grid-template-columns:260px 1fr;gap:4px 16px;margin:10px 0;align-items:start}
.row small{display:block;color:#4d5f53}
input[type=text],input[type=password],select,textarea{width:100%;font:inherit;padding:7px 10px;
 border:1px solid #9fb0a4;border-radius:6px;background:#fff;color:inherit}
input[type=checkbox]{width:18px;height:18px;margin:4px 0;accent-color:#1d5138;justify-self:start}
textarea{min-height:110px;resize:vertical}
textarea.cv{min-height:420px}
button{font:inherit;cursor:pointer;border:0;border-radius:6px;padding:7px 14px;
 background:#dfe8e0;color:#17231c}
button:hover{background:#cddbd0}
button.main{background:#1d5138;color:#fff}
button.main:hover{background:#143a28}
.acts{display:flex;flex-wrap:wrap;gap:8px;margin-top:10px}
.note{background:#dfe8e0;border-radius:6px;padding:8px 14px}
.err{background:#f6dcd3;border-radius:6px;padding:8px 14px}
table{width:100%;border-collapse:collapse;background:#fff;border-radius:8px}
th,td{text-align:left;padding:8px 12px;vertical-align:top;overflow-wrap:anywhere}
tbody tr:nth-child(odd){background:#eaf0e9}
.scroll{overflow-x:auto}
@media(max-width:640px){.row{grid-template-columns:1fr}main,header{padding-left:16px;
 padding-right:16px}}
"""


def page(request: Request, title: str, body: str, *, error: str = "",
         status: int = 200, head: str = "") -> HTMLResponse:
    nav = "".join(
        f'<a href="{href or "./"}"{" class=on" if request.url.path == "/" + href else ""}>{name}</a>'
        for href, name in PAGES)
    message = MESSAGES.get(request.query_params.get("m", ""), "")
    notes = f'<p class="note">{message}</p>' if message else ""
    if error:
        notes += f'<p class="err">{escape(error)}</p>'
    return HTMLResponse(
        '<!doctype html><html lang="ru"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f"{head}<title>{title} · jobber</title><style>{CSS}</style></head><body>"
        f"<header><b>jobber</b><nav>{nav}</nav></header>"
        f"<main><h1>{title}</h1>{notes}{body}</main></body></html>", status_code=status)


def safe_href(url: str) -> str | None:
    """Ссылки из чужого текста: только веб, почта и Telegram."""
    try:
        scheme = urlsplit(url).scheme.lower()
    except ValueError:  # например, «http://[» из чужого текста
        return None
    return url if scheme in ("http", "https", "mailto", "tg") else None


def link(url: str, label: str) -> str:
    href = safe_href(url or "")
    if not href:
        return escape(label)
    return (f'<a href="{escape(href)}" target="_blank" rel="noopener noreferrer">'
            f"{escape(label)}</a>")


def _contact(value: str) -> str:
    if value.startswith("@"):
        return link(f"https://t.me/{value[1:]}", value)
    if "://" not in value and "@" in value:
        return link(f"mailto:{value}", value)
    return link(value, value)


def hidden(request: Request, **values: Any) -> str:
    values = {"csrf": request.app.state.csrf, **values}
    return "".join(f'<input type="hidden" name="{k}" value="{escape(str(v))}">'
                   for k, v in values.items())


async def checked_form(request: Request) -> Any:
    form = await request.form(max_files=1, max_fields=300, max_part_size=1024 * 1024)
    token = str(form.get("csrf", ""))
    if not secrets.compare_digest(token.encode(), request.app.state.csrf.encode()):
        return None
    return form


def back(path: str) -> RedirectResponse:
    return RedirectResponse(path, status_code=303)


FORBIDDEN = PlainTextResponse("нет CSRF-токена: обновите страницу", 403)


# --- вакансии ---

def _card(request: Request, item: dict[str, Any], current: str) -> str:
    meta = " · ".join(escape(str(x)) for x in (
        item["company"], item["salary"], item["source"], item["dialog_title"],
        (item["published_at"] or "")[:10]) if x)
    extra = ""
    if item["contacts"]:
        extra += f"<p>Контакты: {', '.join(_contact(c) for c in item['contacts'])}</p>"
    if item["needs_click"]:
        extra += "<p>Нужен клик: контакты открываются на сайте.</p>"
    if item["reason"]:
        extra += f'<p class="dim">Причина: {escape(item["reason"])}</p>'
    buttons = "".join(
        f'<button name="status" value="{code}">{label}</button>'
        for code, label in STATUSES.items() if code not in (item["status"], "filtered"))
    return (
        f"<article><h3>{link(item['link'], item['title'] or 'без названия')}</h3>"
        f'<p class="dim">#{item["id"]} · {meta}</p>{extra}'
        f"<details><summary>Текст</summary><pre>{escape(item['text'] or '')}</pre></details>"
        f'<form method="post" action="item" class="acts">'
        f"{hidden(request, id=item['id'], back=current)}{buttons}</form></article>")


async def inbox_page(request: Request) -> HTMLResponse:
    current = request.query_params.get("status", "new")
    if current not in STATUSES:
        current = "new"
    box = Inbox()
    counts = box.counts()
    tabs = "".join(
        f'<a href="./?status={code}"{" class=on" if code == current else ""}>'
        f"{label} {counts[code]}</a>" for code, label in STATUSES.items())
    items = box.list(current, 200)
    body = "".join(_card(request, i, current) for i in items) or (
        "<p>Здесь пусто. Запустить сбор можно на странице «Сбор».</p>")
    return page(request, "Вакансии", f'<div class="tabs">{tabs}</div>{body}')


async def set_status(request: Request):
    form = await checked_form(request)
    if form is None:
        return FORBIDDEN
    current = str(form.get("back", "new"))
    current = current if current in STATUSES else "new"
    try:
        Inbox().set_status(int(str(form.get("id"))), str(form.get("status")))
    except (ValueError, OverflowError):
        return PlainTextResponse("неверные данные", 400)
    return back(f"./?status={current}&m=status")


# --- состояние сбора ---

def is_running() -> bool:
    _children[:] = [p for p in _children if p.poll() is None]
    if _children:  # только что запущенный мог ещё не взять замок
        return True
    try:
        with collector.lock():
            return False
    except collector.Busy:
        return True


def start_collect() -> None:
    log = data_dir("logs", "admin-run.log")
    log.parent.mkdir(parents=True, exist_ok=True)
    env = {**os.environ, "PYTHONPATH": str(PACKAGE_ROOT)}
    with open(log, "w") as out:
        _children.append(subprocess.Popen(
            [sys.executable, "-P", "-m", "service", "collect", "--quiet"],
            cwd=PACKAGE_ROOT, env=env, stdout=out, stderr=out, start_new_session=True))


async def state_page(request: Request) -> HTMLResponse:
    config = load_config()
    agent = launchd.status()
    enabled = config.get("schedule", {}).get("enabled", True)
    running = is_running()
    rows = "".join(
        "<tr><td>{}</td><td>{}</td><td>{}</td><td>{}</td></tr>".format(
            escape(r["source"]),
            escape((r["finished_at"] or "").replace("T", " ")[:19]),
            escape(f"новых {r['stats'].get('new', 0)}, открыто {r['stats'].get('opened', 0)} "
                   f"из {r['stats'].get('dialogs', 0)}, запросов {r['stats'].get('requests', 0)}, "
                   f"{r['stats'].get('seconds', 0)} с"),
            escape(r["error"] or "нет")
            + (f"<br>пауза до {escape(r['retry_after'][:19])}" if r["retry_after"] else ""))
        for r in Inbox().runs()) or '<tr><td colspan="4">Обходов ещё не было.</td></tr>'
    body = (
        f"<p>Автосбор: {'включён' if enabled else 'выключен в настройках'}. "
        f"Агент launchd: {'работает' if agent['loaded'] else 'не установлен'}"
        f"{'' if agent['loaded'] else ' (jobber collector on)'}.</p>"
        f'<form method="post" action="run">{hidden(request)}'
        f'<button class="main">Запустить сейчас</button></form>'
        f"<p>{'Сейчас идёт сбор, страница обновляется сама.' if running else ''}</p>"
        '<div class="scroll"><table><thead><tr><th>Источник</th><th>Закончил (UTC)</th>'
        f"<th>Итог</th><th>Ошибка</th></tr></thead><tbody>{rows}</tbody></table></div>")
    refresh = '<meta http-equiv="refresh" content="3">' if running else ""
    return page(request, "Сбор", body, head=refresh)


async def run_now(request: Request):
    if await checked_form(request) is None:
        return FORBIDDEN
    if is_running():
        return back("state?m=busy")
    start_collect()
    return back("state?m=started")


# --- настройки ---

def _input(field: Field, value: Any) -> str:
    name = f'name="{field.path}" id="{field.path}"'
    if field.kind == "bool":
        return f'<input type="checkbox" {name}{" checked" if value else ""}>'
    if field.kind == "lines":
        return f"<textarea {name}>{escape(chr(10).join(str(v) for v in value or []))}</textarea>"
    text = "" if value is None else str(value)
    if field.kind == "choice":
        options = "".join(
            f'<option value="{c}"{" selected" if c == text else ""}>{c or "не указано"}</option>'
            for c in field.choices)
        return f"<select {name}>{options}</select>"
    return f'<input type="text" {name} value="{escape(text)}">'


def _settings(request: Request, error: str = "") -> HTMLResponse:
    config = load_config()
    parts = []
    for title, fields in SECTIONS:
        parts.append(f"<h2>{title}</h2>")
        for f in fields:
            hint = f"<small>{escape(f.hint)}</small>" if f.hint else (
                "<small>по одному на строку</small>" if f.kind == "lines" else "")
            parts.append(f'<div class="row"><label for="{f.path}">{f.label}{hint}</label>'
                         f"{_input(f, get_value(config, f.path))}</div>")
    parts.append(
        '<div class="row"><label for="imap_password">пароль приложения IMAP'
        "<small>обязателен при смене IMAP-сервера</small></label>"
        '<input type="password" name="imap_password" id="imap_password" autocomplete="off">'
        "</div>")
    body = (f'<form method="post" action="settings">{hidden(request)}{"".join(parts)}'
            '<div class="acts"><button class="main">Сохранить</button></div></form>')
    return page(request, "Настройки", body, error=error, status=400 if error else 200)


async def settings_page(request: Request):
    if request.method == "GET":
        return _settings(request)
    form = await checked_form(request)
    if form is None:
        return FORBIDDEN
    try:
        updates = changes(form, load_config())
    except ValueError as e:
        return _settings(request, str(e))
    password = str(form.get("imap_password") or "").strip()
    if "sources.linkedin.imap_host" in updates and not password:
        # иначе сохранённый пароль уйдёт на новый сервер
        return _settings(request, "Сменили IMAP-сервер: введите пароль приложения заново.")
    if not updates and not password:
        return back("settings?m=same")
    if password:
        try:
            host = updates.get("sources.linkedin.imap_host") or get_value(
                load_config(), "sources.linkedin.imap_host")
            update_env({"LINKEDIN_IMAP_PASSWORD": password, "LINKEDIN_IMAP_HOST": str(host)})
        except ValueError:
            return _settings(request, "Пароль с переносом строки.")
    if updates:
        save_config(updates)
    return back("settings?m=saved")


# --- резюме ---

def _resume(request: Request, error: str = "") -> HTMLResponse:
    cv = DEFAULT_CV_PATH.read_text(encoding="utf-8") if DEFAULT_CV_PATH.exists() else ""
    body = (
        '<form method="post" action="upload" enctype="multipart/form-data">'
        f'{hidden(request)}<p>PDF, DOCX, TXT или MD до 5 МБ. Текст файла заменит cv.md.</p>'
        '<div class="acts"><input type="file" name="file" accept=".pdf,.docx,.txt,.md" required>'
        "<button>Загрузить</button></div></form><h2>cv.md</h2>"
        f'<form method="post" action="resume">{hidden(request)}'
        f'<textarea class="cv" name="cv">{escape(cv)}</textarea>'
        '<div class="acts"><button class="main">Сохранить</button></div></form>')
    return page(request, "Резюме", body, error=error, status=400 if error else 200)


async def resume_page(request: Request):
    if request.method == "GET":
        return _resume(request)
    form = await checked_form(request)
    if form is None:
        return FORBIDDEN
    text = str(form.get("cv", "")).replace("\r\n", "\n")
    if not text.strip():
        return _resume(request, "Пустое резюме не сохраняю.")
    write_cv_markdown(text, DEFAULT_CV_PATH)
    return back("resume?m=saved")


async def upload(request: Request):
    form = await checked_form(request)
    if form is None:
        return FORBIDDEN
    file = form.get("file")
    suffix = Path(getattr(file, "filename", "") or "").suffix.lower()
    if suffix not in (".pdf", ".docx", ".txt", ".md"):
        return _resume(request, "Нужен файл pdf, docx, txt или md.")
    data = await file.read(MAX_UPLOAD + 1)
    if len(data) > MAX_UPLOAD:
        return _resume(request, "Файл больше 5 МБ.")
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / f"cv{suffix}"
        path.write_bytes(data)
        try:
            text = extract_text(path)
        except Exception:  # noqa: BLE001 — повреждённый файл не должен ронять страницу
            return _resume(request, "Не удалось прочитать файл.")
    if not text.strip():
        return _resume(request, "В файле нет текста (возможно, это скан).")
    write_cv_markdown(text, DEFAULT_CV_PATH)
    return back("resume?m=uploaded")


# --- секреты: значения не показываются, только записываются ---

async def secrets_page(request: Request):
    if request.method == "POST":
        form = await checked_form(request)
        if form is None:
            return FORBIDDEN
        updates = {k: str(form.get(k)).strip() for k in SECRETS if str(form.get(k) or "").strip()}
        if not updates:
            return back("secrets?m=same")
        if "LINKEDIN_IMAP_PASSWORD" in updates:  # пароль действует только для этого сервера
            updates["LINKEDIN_IMAP_HOST"] = str(
                get_value(load_config(), "sources.linkedin.imap_host"))
        try:
            update_env(updates)
        except ValueError:
            return PlainTextResponse("значение с переносом строки", 400)
        return back("secrets?m=saved")
    current = dotenv_values(env_path()) if env_path().exists() else {}
    rows = "".join(
        f'<div class="row"><label for="{key}">{label}<small>'
        f"{'задано' if current.get(key) else 'не задано'}</small></label>"
        f'<input type="password" name="{key}" id="{key}" autocomplete="off"></div>'
        for key, label in SECRETS.items())
    body = ("<p>Пустое поле не меняет значение. Код Telegram и пароль 2FA вводятся только "
            "в терминале: jobber login.</p>"
            f'<form method="post" action="secrets">{hidden(request)}{rows}'
            '<div class="acts"><button class="main">Сохранить</button></div></form>')
    return page(request, "Секреты", body)


def create_app(token: str | None = None) -> Any:
    app = Starlette(routes=[
        Route("/", inbox_page),
        Route("/item", set_status, methods=["POST"]),
        Route("/state", state_page),
        Route("/run", run_now, methods=["POST"]),
        Route("/settings", settings_page, methods=["GET", "POST"]),
        Route("/resume", resume_page, methods=["GET", "POST"]),
        Route("/upload", upload, methods=["POST"]),
        Route("/secrets", secrets_page, methods=["GET", "POST"]),
    ])
    app.state.csrf = secrets.token_urlsafe(32)
    guarded = Guard(app, token or secrets.token_urlsafe(32))
    guarded.state = app.state
    return guarded


def serve(port: int) -> None:
    token = secrets.token_urlsafe(32)  # новый на каждый запуск, в логи не пишется
    print(f"Админка: http://127.0.0.1:{port}/?token={token}\n"
          "Ссылка одноразовая. Остановить: Ctrl+C", flush=True)
    uvicorn.run(create_app(token), host="127.0.0.1", port=port, log_level="warning",
                access_log=False)
