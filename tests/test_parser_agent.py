"""The fences and the judge around the parser agent. No agent and no network is used here."""

from pathlib import Path

import pytest

from jobradar.discovery.career_pages import Page, career_links, job_group
from jobradar.discovery.terms import judge
from jobradar.parser_agent.evaluate import SavedPage, evaluate, run_parser
from jobradar.parser_agent.run import split
from jobradar.parser_agent.static_check import problems

GOOD = '''
import re
from urllib.parse import urljoin
from selectolax.lexbor import LexborHTMLParser
from jobradar.parsers.base import ParsedJob, ParseError, ParseResult
VERSION = "1"
def job_id(url):
    return re.search(r"/job/(\\d+)", url).group(1)
def parse(body, ctx):
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return ParseResult([ParsedJob(job_id(ctx.url), ctx.url, tree.css_first("h1").text(),
                                      description_html=tree.css_first("article").html)])
    jobs = [ParsedJob(job_id(a.attributes["href"]), urljoin(ctx.url, a.attributes["href"]), a.text())
            for a in tree.css("ul.jobs a")]
    if not jobs:
        raise ParseError("no list")
    return ParseResult(jobs, next_urls=[(j.url, "detail") for j in jobs])
'''
TITLES = ["Cook", "Driver", "Accountant", "Welder"]
WHEN = "2026-12-25T00:00:00+00:00"


@pytest.fixture
def pages(tmp_path: Path) -> list[SavedPage]:
    links = "".join(f'<li><a href="/job/{i}">{t}</a></li>' for i, t in enumerate(TITLES))
    out = []

    def add(name: str, url: str, kind: str, html: str) -> None:
        (tmp_path / name).write_text(html)
        out.append(SavedPage(str(tmp_path / name), url, kind, "t", WHEN))

    add("listing.html", "https://a.example/jobs", "listing", f'<a href="/about">About</a><ul class="jobs">{links}</ul>')
    for i, t in enumerate(TITLES):
        add(f"d{i}.html", f"https://a.example/job/{i}", "detail",
            f"<h1>{t}</h1><article>{(t + ' work, described in detail. ') * 12}</article>")
    return out


def write(tmp_path: Path, code: str) -> Path:
    path = tmp_path / "parser.py"
    path.write_text(code)
    return path


@pytest.mark.parametrize("line", [
    "import os", "import subprocess", "from urllib.request import urlopen", "import urllib.request", "x = open('a')",
    "eval('1')", "__import__('os')", "getattr(re, 'x')", "().__class__", "import json; json.codecs.open('a')",
    "from jobradar import db", "from json import codecs", "from . import x"])
def test_static_check_rejects(line: str) -> None:
    assert problems(GOOD + line + "\n")


def test_static_check_accepts_a_normal_parser() -> None:
    assert problems(GOOD) == []


@pytest.mark.parametrize("code", [
    "open('/etc/passwd').read()", "import socket; socket.create_connection(('127.0.0.1', 9))",
    "import subprocess; subprocess.run(['true'])", "import os; os.system('true')", "x = 'a' * 10**11",
    "open('/tmp/x', 'w')"])
def test_runner_stops_what_the_static_check_missed(tmp_path: Path, pages: list[SavedPage], code: str) -> None:
    path = write(tmp_path, f"def parse(body, ctx):\n    {code}\n    raise SystemError('fence is open')\n")
    (result,) = run_parser(path, pages[:1])
    assert "error" in result and "fence is open" not in result["error"]


def test_good_parser_passes(tmp_path: Path, pages: list[SavedPage]) -> None:
    r = evaluate(write(tmp_path, GOOD), pages, {p.url for p in pages}, {"https://a.example/about"}, [])
    assert r.ok, r.messages
    assert r.numbers["reference"] == "h1" and r.numbers["details_ok"] == 4


@pytest.mark.parametrize("old,new,category", [
    ('"ul.jobs a"', '"a"', "exception"),                                  # /about has no id
    ("a.text())\n", "'Job offer')\n", "listing_title"),
    ("ParsedJob(job_id(ctx.url), ctx.url", "ParsedJob('x' + job_id(ctx.url), ctx.url", "detail_id"),
    ("ParsedJob(job_id(ctx.url), ctx.url", "ParsedJob(job_id(ctx.url), ctx.url + '?a=1'", "detail_url"),
    ('tree.css_first("h1").text()', '"Careers at A"', "detail_title"),
    ('description_html=tree.css_first("article").html', "description_html='short'", "detail_text"),
    ('description_html=tree.css_first("article").html', "description_html='We are a nice company. ' * 20", "same_text"),
    ("ParsedJob(job_id(a.attributes", "ParsedJob(str(ctx.captured_at) + job_id(a.attributes", "unstable_ids"),
    ('next_urls=[(j.url, "detail") for j in jobs]', "next_urls=[]", "next_urls"),
])
def test_bad_parsers_fail(tmp_path: Path, pages: list[SavedPage], old: str, new: str, category: str) -> None:
    assert old in GOOD
    r = evaluate(write(tmp_path, GOOD.replace(old, new)), pages, {p.url for p in pages}, set(), [])
    assert not r.ok and category in r.categories


def test_hard_coded_train_answers_fail_on_holdout(tmp_path: Path, pages: list[SavedPage]) -> None:
    code = GOOD.replace('tree.css_first("h1").text()', '{"0": "Cook", "1": "Driver"}[job_id(ctx.url)]')
    path = write(tmp_path, code)
    train = pages[:3]
    assert evaluate(path, train, {p.url for p in train}, set(), []).ok
    assert not evaluate(path, pages, {p.url for p in pages[3:]}, set(), []).ok


def test_split_keeps_holdout_pages_apart() -> None:
    saved = [{"type": "listing", "url": "l"}, {"type": "page", "url": "p2"}, {"type": "page", "url": "p3"},
             *({"type": "detail", "url": str(i)} for i in range(8))]
    train, holdout = split(saved)
    assert not {p["url"] for p in train} & {p["url"] for p in holdout}
    assert len(train) + len(holdout) == len(saved)
    assert {"l", "p2"} <= {p["url"] for p in train} and "p3" in {p["url"] for p in holdout}
    assert len(split([{"type": "listing", "url": "l"}, *({"type": "detail", "url": str(i)} for i in range(3))])[1]) == 1


def test_finder_follows_career_words_and_skips_the_menu() -> None:
    home = Page("https://a.example/", "https://a.example/", 200, "<a href='/apie'>Apie mus</a><a href='/karjera'>Karjera</a>"
                .encode())
    assert career_links(home) == ["https://a.example/karjera"]
    rows = "".join(f"<a href='/karjera/{s}'>{t}</a>" for s, t in [
        ("vadybininkas", "Vadybininkas (-ė)"), ("vairuotojas", "Vairuotojas"), ("inzinierius", "Inžinierius")])
    listing = Page("", "https://a.example/karjera", 200, f"<a href='/apie'>Apie mus</a>{rows}".encode())
    group = job_group(listing, {"https://a.example/apie"})
    assert group and len(group.links) == 3


def test_terms_ban_needs_automation_and_prohibition_together() -> None:
    assert judge("You may not use any robot, spider or scraper to access the site.")["ban"]
    assert not judge("Our production line uses automated systems and robots.")["ban"]
    assert not judge("You may not copy the logo.")["ban"]
