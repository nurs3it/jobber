"""Парсеры досок и LinkedIn на выдуманных фикстурах (без реальных вакансий и людей)."""

from __future__ import annotations

import asyncio
import json
import ssl
import urllib.request
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage

import pytest

from core.config import load_config, update_env
from core.paths import env_path
from sources.linkedin import source as linkedin
from sources.linkedin.source import LinkedInSource, parse_alert
from sources.web import parsers
from sources.web.html import to_text
from sources.web.source import WebSource, _SameSiteRedirect, same_site

NOW = datetime(2026, 12, 28, tzinfo=UTC)

RSS = """<?xml version="1.0"?><rss><channel><item>
<title>{title}</title><link>https://example.test/v/1</link><guid>1</guid>
<author>Ромашка</author><pubDate>Fri, 25 Dec 2026 10:00:00 +0300</pubDate>
<description>&lt;p&gt;Требуемые навыки: #React, #TypeScript.&lt;/p&gt;</description>
<category>react</category><region>Anywhere</region></item></channel></rss>"""

HIREHI_LIST = """<div><a class="job-card" href="/development/frontend-1" data-id="1">
<div class="job-company-name"><span class="job-company-name-text">Ромашка</span></div>
<div data-date="2026-12-27T10:00:00Z">сегодня</div><div class="job-title">React developer</div>
<div><span class="job-salary-value">зп не указана</span></div>
<div class="job-tag job-level">senior</div></a></div>"""

HIREHI_PAGE = """<main><div class="va-part vacancy-details-section"><h2>Задачи</h2>
<p>Писать интерфейсы</p></div><a class="job-card" href="/x">Чужая вакансия</a></main>"""

GEEKJOB_LIST = """<ul><li class="collection-item avatar">
<div class="info"><a href="/vacancy/abc"><span class="salary">100K ₽</span></a></div>
<p class="truncate vacancy-name"><a href="/vacancy/abc" class="title">React developer</a></p>
<p class="truncate company-name"><a href="/vacancy/abc"> Ромашка</a></p>
<div class="info"><span class="remote-label">remote</span></div>
<time class="truncate datetime-info"><a href="/vacancy/abc">30 декабря</a></time></li></ul>"""

GEEKJOB_PAGE = ('<script type="application/ld+json">{"@type": "JobPosting", '
                '"description": "<p>Описание</p>"}</script>')


def test_rss_parsers():
    habr = parsers.habr(RSS.format(title="Требуется «React developer» (Город)"))[0]
    assert (habr.title, habr.company, habr.tags) == (
        "React developer", "Ромашка", ["React", "TypeScript"])
    assert habr.date.utcoffset() == timedelta(hours=3)
    wwr = parsers.weworkremotely(RSS.format(title="Acme: React developer"))[0]
    assert (wwr.company, wwr.title) == ("Acme", "React developer")
    djinni = parsers.djinni(RSS.format(title="React developer"))[0]
    assert djinni.tags == ["react"] and "#React" in djinni.text


def test_json_parsers():
    remoteok = parsers.remoteok(json.dumps([{"legal": "x"}, {
        "id": "5", "position": "React dev", "company": "A", "tags": ["react"],
        "url": "https://example.test/5", "date": "2026-12-26T01:00:00+00:00",
        "salary_min": 100, "salary_max": 200, "description": "<p>d</p>"}]))
    assert len(remoteok) == 1 and remoteok[0].salary == "$100–200"
    himalayas = parsers.himalayas(json.dumps({"jobs": [{
        "guid": "g", "title": "React dev", "companyName": "A", "pubDate": 1798000000,
        "locationRestrictions": ["France"], "description": "<p>d</p>"}]}))
    assert himalayas[0].text.startswith("Location: France")
    remotive = parsers.remotive(json.dumps({"jobs": [{
        "id": 7, "title": "React dev", "publication_date": "2026-12-18T17:17:18"}]}))
    assert remotive[0].date.tzinfo


def test_geekjob_new_year():
    assert parsers.ru_date("30 декабря", NOW).year == 2026
    assert parsers.ru_date("30 декабря", datetime(2027, 1, 2, tzinfo=UTC)).year == 2026
    assert parsers.ru_date("вчера", NOW) is None
    job = parsers.geekjob_list(GEEKJOB_LIST, NOW)[0]
    assert (job.id, job.title, job.company, job.salary) == (
        "abc", "React developer", "Ромашка", "100K ₽")
    assert "remote" in job.text
    assert parsers.geekjob_detail(GEEKJOB_PAGE) == "Описание"


def collect(source, since=None):
    async def run():
        dialog = [d async for d in source.iter_dialogs()][0]
        return [m async for m in source.iter_new_messages(dialog, None, since=since)]
    return asyncio.run(run())


def test_hirehi_opens_page_only_for_new_matching():
    urls = []

    def fetch(url):
        urls.append(url)
        return HIREHI_LIST if url.endswith("/vacancies/frontend") else HIREHI_PAGE

    config = load_config()
    config["filters"]["roles"] = ["React"]
    source = WebSource("hirehi", config, fetcher=fetch)
    [msg] = collect(source)
    assert msg.needs_click and msg.salary is None
    assert "Писать интерфейсы" in msg.text and "Чужая" not in msg.text
    assert urls == ["https://hirehi.ru/vacancies/frontend",
                    "https://hirehi.ru/development/frontend-1"]

    urls.clear()
    source = WebSource("hirehi", config, fetcher=fetch)
    source.known = lambda _id: True
    assert collect(source) == [] and len(urls) == 1


def himalayas_page(*ids):
    return json.dumps({"jobs": [{"guid": i, "title": "React dev"} for i in ids]})


def himalayas_source(pages, **cfg):
    """pages: ответы по порядку запросов, дальше пусто."""
    urls = []

    def fetch(url):
        urls.append(url)
        return pages[len(urls) - 1] if len(urls) <= len(pages) else himalayas_page()

    config = load_config()
    config["sources"]["himalayas"] = {"queries": ["react"], **cfg}
    return WebSource("himalayas", config, fetcher=fetch), urls


def test_himalayas_country_reads_all_pages():
    source, urls = himalayas_source([himalayas_page("a"), himalayas_page("b")], country="KZ")
    assert [m.message_id for m in collect(source)] == ["a", "b"]
    base = "https://himalayas.app/jobs/api/search?q=react&sort=recent&country=KZ"
    assert urls == [base, f"{base}&page=2", f"{base}&page=3"]


def test_himalayas_country_page_limit():
    source, urls = himalayas_source([himalayas_page(str(i)) for i in range(50)], country="KZ")
    collect(source)
    assert len(urls) == 5


def test_himalayas_empty_country_result_is_not_an_error():
    source, urls = himalayas_source([], country="KZ", queries=["vue", "react"])
    assert collect(source) == [] and len(urls) == 2
    source, _ = himalayas_source(['{"error": "x"}'], country="KZ")
    with pytest.raises(KeyError):
        collect(source)


def test_himalayas_without_country_reads_one_page():
    source, urls = himalayas_source([himalayas_page("a"), himalayas_page("b")])
    collect(source)
    assert urls == ["https://himalayas.app/jobs/api/search?q=react&sort=recent"]


def alert():
    mail = EmailMessage()
    mail["Date"] = "Sun, 27 Dec 2026 10:00:00 +0000"
    mail.set_content("text")
    mail.add_alternative(
        '<table><tr><td><a href="https://www.linkedin.com/comm/jobs/view/1234567890/?t=x">'
        '<img src="x"></a></td><td><a href="https://www.linkedin.com/comm/jobs/view/'
        '1234567890/?t=y">React developer</a><p>Ромашка · Remote</p></td></tr></table>',
        subtype="html")
    return mail


def test_linkedin_alert():
    assert parse_alert(alert()) == [
        {"id": "1234567890", "title": "React developer", "about": "Ромашка · Remote"}]
    source = LinkedInSource(load_config(), fetch_mail=lambda cfg, since: [alert().as_bytes()])
    [msg] = collect(source)
    assert msg.company == "Ромашка"
    assert msg.link == "https://www.linkedin.com/jobs/view/1234567890/"


def test_broken_source_does_not_stop_others(tmp_path):
    from service import collector
    from storage.inbox import Inbox

    def broken(url):
        raise OSError("сайт недоступен")

    config = load_config()
    config["filters"]["roles"] = ["React"]
    good = RSS.format(title="Требуется «React developer»")
    good = good.replace("25 Dec 2026", datetime.now(UTC).strftime("%d %b %Y"))
    good = good.replace("Fri, ", "")
    result = asyncio.run(collector.collect(
        config, inbox=Inbox(tmp_path / "db"),
        sources=[WebSource("djinni", config, fetcher=broken),
                 WebSource("habr", config, fetcher=lambda url: good)]))
    assert result["sources"]["djinni"]["ok"] is False
    assert result["sources"]["habr"]["new"] == 1


def test_imap_verifies_certificate(monkeypatch):
    seen = {}

    class Box:
        def __init__(self, host, **kwargs):
            seen.update(kwargs)
            raise OSError("стоп")

    update_env({"LINKEDIN_IMAP_USER": "u", "LINKEDIN_IMAP_PASSWORD": "p"})
    monkeypatch.setattr(linkedin.imaplib, "IMAP4_SSL", Box)
    with pytest.raises(OSError):
        linkedin._fetch_mail({}, NOW)
    context = seen["ssl_context"]
    assert context.verify_mode == ssl.CERT_REQUIRED and context.check_hostname


@pytest.mark.parametrize("href", ["//evil.test/x", "@evil.test/x", ".evil.test/x",
                                  "https://evil.test/x", "/\\evil.test"])
def test_foreign_href_is_ignored(href):
    assert parsers.geekjob_list(GEEKJOB_LIST.replace("/vacancy/abc", href), NOW) == []
    assert parsers.hirehi_list(HIREHI_LIST.replace("/development/frontend-1", href)) == []


def test_fetch_stays_on_site():
    origin = "https://geekjob.ru/vacancies"
    assert same_site("https://www.geekjob.ru/vacancy/1", origin)
    for url in ("http://geekjob.ru/x", "https://geekjob.ru.evil.test/x",
                "https://geekjob.ru@evil.test/x", "file:///etc/passwd", "https://["):
        assert not same_site(url, origin), url
    handler = _SameSiteRedirect()
    with pytest.raises(ValueError):
        handler.redirect_request(urllib.request.Request(origin), None, 302, "", {},
                                 "https://evil.test/")


def test_bad_record_does_not_drop_the_rest():
    jobs = parsers.remoteok(json.dumps([
        "мусор", {"id": "1", "position": "A", "salary_min": "много"},
        {"id": "2", "position": "B"}]))
    assert [j.title for j in jobs] == ["B"]


def test_deeply_nested_html():
    deep = "<div>" * 20000 + "текст" + "</div>" * 20000
    assert to_text(deep) == "текст"
    assert parsers.hirehi_detail(deep) == ""


def test_mcp_collect_now_refuses_disabled_source():
    from mcp_server import server

    result = asyncio.run(server.collect_now("remotive"))
    assert "выключен" in result["error"]


def test_imap_password_is_bound_to_host(monkeypatch):
    used = []

    class Box:
        def __init__(self, host, **_kwargs):
            used.append(host)
            raise OSError("стоп")

    env_path().unlink(missing_ok=True)
    monkeypatch.setenv("LINKEDIN_IMAP_PASSWORD", "старый-из-окружения")
    monkeypatch.setattr(linkedin.imaplib, "IMAP4_SSL", Box)
    with pytest.raises(RuntimeError, match="нет LINKEDIN"):
        linkedin._fetch_mail({}, NOW)
    update_env({"LINKEDIN_IMAP_USER": "u", "LINKEDIN_IMAP_PASSWORD": "p"})
    with pytest.raises(RuntimeError, match="другого сервера"):
        linkedin._fetch_mail({"imap_host": "imap.other.test"}, NOW)
    assert used == []
    update_env({"LINKEDIN_IMAP_HOST": "imap.other.test"})
    with pytest.raises(OSError):
        linkedin._fetch_mail({"imap_host": "imap.other.test"}, NOW)
    assert used == ["imap.other.test"]
    env_path().unlink()
