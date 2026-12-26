"""One small made-up feed per hiring platform, plus answers that must be errors."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

import pytest

from jobradar.parsers.base import ParseContext, ParseError, ParseResult
from jobradar.parsers.registry import PLATFORMS, get_parser

NOW = datetime(2026, 12, 25, tzinfo=UTC)


def parse(kind: str, body: Any, url: str = "http://x.test/feed") -> ParseResult:
    raw = body.encode() if isinstance(body, str) else json.dumps(body).encode()
    return get_parser(kind)[0](raw, ParseContext(url, "feed", "acme", NOW))


GREENHOUSE = {"jobs": [{
    "id": 7, "absolute_url": "http://x.test/7", "title": "Engineer", "location": {"name": "Vilnius"},
    "content": "&lt;p&gt;Text&lt;/p&gt;", "departments": [{"name": "IT"}], "internal_job_id": 70,
    "first_published": "2026-12-01T00:00:00Z", "company_name": "Acme"}], "meta": {"total": 1}}


def test_greenhouse() -> None:
    r = parse("greenhouse", GREENHOUSE)
    j = r.jobs[0]
    assert (j.external_id, j.requisition_id, j.department, j.location_raw) == ("7", "70", "IT", "Vilnius")
    assert j.description_html == "<p>Text</p>"
    assert r.complete and r.expected_count == 1 and r.company_name == "Acme"


def test_greenhouse_that_shows_fewer_jobs_than_it_claims_is_incomplete() -> None:
    assert not parse("greenhouse", {**GREENHOUSE, "meta": {"total": 5}}).complete


@pytest.mark.parametrize("kind", ["lever", "lever_eu"])
def test_lever(kind: str) -> None:
    j = parse(kind, [{
        "id": "a", "hostedUrl": "http://x.test/a", "text": "Engineer", "createdAt": 1764590400000,
        "categories": {"allLocations": ["Riga", "Berlin"], "team": "Data", "commitment": "Full-time"},
        "description": "<p>Intro</p>", "lists": [{"text": "Must", "content": "<li>SQL</li>"}],
        "country": "LV", "workplaceType": "hybrid",
        "salaryRange": {"min": 10, "max": 20, "currency": "EUR", "interval": "per-hour-wage"}}]).jobs[0]
    assert (j.location_raw, j.country, j.workplace) == ("Riga, Berlin", "LV", "hybrid")
    assert (j.salary_min, j.salary_max, j.salary_currency) == (10, 20, "EUR")
    assert "SQL" in (j.description_html or "") and j.published_at and j.published_at.year == 2025


def test_ashby() -> None:
    base = {"id": "a", "jobUrl": "http://x.test/a", "title": "Engineer", "location": "Tallinn",
            "secondaryLocations": [{"location": "Riga"}], "publishedAt": "2026-12-01T00:00:00Z",
            "address": {"postalAddress": {"addressCountry": "Estonia"}}, "isRemote": True,
            "compensation": {"summaryComponents": [
                {"compensationType": "EquityPercentage", "minValue": 1},
                {"compensationType": "Salary", "minValue": 100, "maxValue": 200, "currencyCode": "USD",
                 "interval": "1 YEAR"}]}}
    r = parse("ashby", {"jobs": [base, {**base, "id": "b", "isListed": False}]})
    assert [j.external_id for j in r.jobs] == ["a"]  # unlisted jobs are not public
    j = r.jobs[0]
    assert (j.location_raw, j.country) == ("Tallinn, Riga", "Estonia")
    assert (j.workplace, j.salary_max) == ("remote", 200)


def test_recruitee() -> None:
    r = parse("recruitee", {"offers": [{
        "id": 5, "careers_url": "http://x.test/o/5", "title": "Baker", "city": "Lyon", "country": "France",
        "country_code": "FR", "description": "<p>A</p>", "requirements": "<p>B</p>", "hybrid": True,
        "on_site": True, "company_name": "Acme", "published_at": "2026-12-01 08:00:00 UTC"}]})
    j = r.jobs[0]
    assert (j.external_id, j.location_raw, j.country, j.workplace) == ("5", "Lyon, France", "FR", "hybrid")
    assert j.description_html == "<p>A</p><p>B</p>" and r.company_name == "Acme"


def test_personio() -> None:
    xml = """<workzag-jobs><position><id>9</id><name>Koch</name><office>Berlin</office>
      <additionalOffices><office>Hamburg</office></additionalOffices>
      <createdAt>2026-12-01T00:00:00+00:00</createdAt><jobDescriptions><jobDescription>
      <name>Aufgaben</name><value><![CDATA[<p>Kochen</p>]]></value></jobDescription></jobDescriptions>
      </position></workzag-jobs>"""
    j = parse("personio", xml, "https://acme.jobs.personio.de/xml").jobs[0]
    assert j.url == "https://acme.jobs.personio.de/job/9"
    assert j.location_raw == "Berlin, Hamburg" and "Kochen" in (j.description_html or "")


def teamtailor_feed(n: int) -> str:
    items = "".join(
        f"<item><title>Job {i}</title><link>https://a.teamtailor.com/jobs/{i}-job</link>"
        "<description>&lt;p&gt;x&lt;/p&gt;</description><remoteStatus>fully</remoteStatus>"
        "<pubDate>Tue, 01 Dec 2026 10:00:00 +0100</pubDate><tt:locations><tt:location>"
        "<tt:city>Oslo</tt:city><tt:country>Norway</tt:country></tt:location></tt:locations></item>"
        for i in range(n))
    return ('<rss xmlns:tt="https://teamtailor.com/locations"><channel><title>Acme</title>'
            f"{items}</channel></rss>")


def test_teamtailor_and_its_pages() -> None:
    url = "https://a.teamtailor.com/jobs.rss?per_page=100&offset=100"
    r = parse("teamtailor", teamtailor_feed(2), url)
    assert r.next_urls == [] and r.jobs[1].external_id == "1"
    assert (r.jobs[0].location_raw, r.jobs[0].workplace) == ("Oslo, Norway", "remote")
    full = parse("teamtailor", teamtailor_feed(100), url)
    assert full.next_urls == [("https://a.teamtailor.com/jobs.rss?per_page=100&offset=200", "feed")]


def test_workable() -> None:
    r = parse("workable", {"name": "Acme", "jobs": [{
        "shortcode": "AB1", "url": "http://x.test/j/AB1", "title": "Coach", "city": "Riga", "state": "",
        "country": "Latvia", "telecommuting": True, "published_on": "2026-12-01"}]})
    j = r.jobs[0]
    assert (j.external_id, j.location_raw, j.workplace) == ("AB1", "Riga, Latvia", "remote")


@pytest.mark.parametrize("kind", sorted(PLATFORMS))
@pytest.mark.parametrize("body", ["<html>Down for maintenance</html>", "", '{"error": "x"}', "[1"])
def test_a_wrong_answer_is_an_error_not_an_empty_board(kind: str, body: str) -> None:
    with pytest.raises(ParseError):
        parse(kind, body)


def test_xml_with_a_dtd_is_refused() -> None:
    with pytest.raises(ParseError):
        parse("personio", '<!DOCTYPE x [<!ENTITY a "b">]><workzag-jobs/>')


def test_tokens_are_escaped_in_urls() -> None:
    assert "/boards/a%2F..%2Fb/jobs" in PLATFORMS["greenhouse"].url("a/../b")
