"""Парсеры досок и LinkedIn на выдуманных фикстурах (без реальных вакансий и людей)."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage

from core.config import load_config
from sources.linkedin.source import LinkedInSource, parse_alert
from sources.web import parsers
from sources.web.source import WebSource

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
