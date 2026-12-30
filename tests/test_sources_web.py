"""Парсеры досок и LinkedIn на выдуманных фикстурах (без реальных вакансий и людей)."""

from __future__ import annotations

import asyncio
import html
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


def test_company_board_parsers():
    [gh] = parsers.greenhouse(json.dumps({"jobs": [{
        "id": 1, "title": "Frontend Engineer", "company_name": "Ромашка",
        "absolute_url": "https://example.test/1", "location": {"name": "Remote - EMEA"},
        "first_published": "2026-12-01T10:00:00-05:00", "updated_at": "2026-12-20T10:00:00-05:00",
        "content": "&lt;p&gt;React &amp;amp; TypeScript&lt;/p&gt;"}]}))
    assert (gh.id, gh.company, gh.date.day) == ("1", "Ромашка", 1)
    assert gh.text == "Location: Remote - EMEA\nReact & TypeScript"

    ashby = parsers.ashby(json.dumps({"jobs": [
        {"id": "a", "title": "Frontend Engineer", "location": "Europe", "isRemote": True,
         "secondaryLocations": [{"location": "Asia"}], "isListed": True,
         "publishedAt": "2026-12-01T10:00:00+00:00", "descriptionPlain": "React",
         "jobUrl": "https://jobs.ashbyhq.com/romashka/a",
         "compensation": {"compensationTierSummary": "$100K"}},
        {"id": "b", "title": "Hidden", "isListed": False}]}))
    assert [(j.id, j.company, j.salary) for j in ashby] == [("a", "romashka", "$100K")]
    assert ashby[0].text.startswith("Location: Europe, Asia, remote\n")

    [lever] = parsers.lever(json.dumps([{
        "id": "l", "text": "Frontend Engineer", "createdAt": 1798000000000,
        "hostedUrl": "https://jobs.lever.co/romashka/l", "workplaceType": "remote",
        "categories": {"allLocations": ["Anywhere"]}, "descriptionPlain": "React",
        "lists": [{"text": "Need", "content": "<li>CSS</li>"}],
        "salaryRange": {"min": 1, "max": 2, "currency": "USD"}}]))
    assert (lever.company, lever.salary, lever.date.year) == ("romashka", "1–2 USD", 2026)
    assert lever.text.split("\n") == ["Location: Anywhere, remote", "React", "Need", "CSS"]


def boards_source(answers, queries):
    def fetch(url):
        body = answers[url.split("/boards/")[1].split("/")[0]]
        if isinstance(body, Exception):
            raise body
        return body

    config = load_config()
    config["sources"]["greenhouse"] = {"queries": queries}
    return WebSource("greenhouse", config, fetcher=fetch)


def test_one_dead_or_empty_board_does_not_stop_others():
    good = json.dumps({"jobs": [{"id": 1, "title": "React dev"}]})
    answers = {"dead": OSError("404"), "empty": '{"jobs": []}', "good": good}
    assert [m.title for m in collect(boards_source(answers, list(answers)))] == ["React dev"]
    with pytest.raises(ValueError, match="ни одна доска"):
        collect(boards_source(answers, ["dead"]))


def test_hackernews_reads_latest_hiring_thread():
    urls = []

    def fetch(url):
        urls.append(url)
        if "author_whoishiring" in url:
            return json.dumps({"hits": [
                {"objectID": "3", "title": "Ask HN: Who wants to be hired? (December 2026)"},
                {"objectID": "2", "title": "Ask HN: Who is hiring? (December 2026)"},
                {"objectID": "1", "title": "Ask HN: Who is hiring? (November 2026)"}]})
        return json.dumps({"hits": [
            {"objectID": "10", "parent_id": 2, "created_at_i": 1798000000,
             "comment_text": "Ромашка | Frontend (React) | REMOTE<p>Пишите на почту"},
            {"objectID": "11", "parent_id": 10, "created_at_i": 1798000000,
             "comment_text": "ответ в ветке"}]})

    [msg] = collect(WebSource("hackernews", load_config(), fetcher=fetch))
    assert (msg.company, msg.title) == ("Ромашка", "Ромашка | Frontend (React) | REMOTE")
    assert msg.link == "https://news.ycombinator.com/item?id=10" and "почту" in msg.text
    assert "story_2" in urls[1] and len(urls) == 2


WEB3_ROW = """<table><tr><th>Job</th></tr><tr data-jobid=7 class="job-row-grid table_row">
<td><a href="{href}"><h2 class="job-title-truncate"> Frontend Engineer </h2></a>
<a href="{href}"><h3> Ромашка </h3></a><span class=job-location-mobile>Remote</span></td>
<td><time datetime="2026-12-29 18:12:51+07:00">15h</time></td>
<td><p class="mb-0 text-salary">$63k - $90k</p></td>
<td><span class="my-badge"><a href="/react-jobs">react</a></span></td></tr></table>"""


def test_web3career_and_ycombinator():
    [job] = parsers.web3career(WEB3_ROW.format(href="/frontend-engineer-romashka/7"))
    assert (job.id, job.title, job.company, job.salary, job.tags) == (
        "7", "Frontend Engineer", "Ромашка", "$63k - $90k", ["react"])
    assert job.link == "https://web3.career/frontend-engineer-romashka/7" and job.date.day == 29
    assert parsers.web3career(WEB3_ROW.format(href="//evil.test/7")) == []

    page = {"props": {"jobPostings": [
        {"id": 5, "title": "Full Stack ", "url": "/companies/romashka/jobs/x", "skills": ["React"],
         "companyName": "Ромашка", "location": "Remote (US)", "salaryRange": "$100K",
         "visa": "US citizen/visa only", "companyOneLiner": "Делаем"},
        {"id": 6, "title": "Evil", "url": "//evil.test/x"}]}}
    body = f'<div data-page="{html.escape(json.dumps(page))}"></div>'
    [job] = parsers.ycombinator(body)
    assert (job.id, job.title, job.salary, job.tags) == ("5", "Full Stack", "$100K", ["React"])
    assert job.link == "https://www.ycombinator.com/companies/romashka/jobs/x"
    assert "Remote (US)" in job.text and "US citizen/visa only" in job.text


def test_source_depth_overrides_default(tmp_path):
    """На доске компании вакансия месячной давности ещё открыта, а в чате уже нет."""
    from service import collector
    from storage.inbox import Inbox

    old = (datetime.now(UTC) - timedelta(days=40)).isoformat()
    board = json.dumps({"jobs": [{"id": 1, "title": "React dev", "first_published": old}]})
    config = load_config()
    config["filters"]["roles"] = ["React"]
    for depth, count in ((None, 0), (90, 1)):
        config["sources"]["greenhouse"] = {"queries": ["good"], "depth_days": depth}
        source = WebSource("greenhouse", config, fetcher=lambda _url: board)
        result = asyncio.run(collector.collect(config, only="greenhouse", sources=[source],
                                               inbox=Inbox(tmp_path / f"{depth}.db")))
        assert len(result["new"]) == count
