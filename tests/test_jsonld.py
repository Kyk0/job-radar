"""Generic JobPosting parser: shapes seen on real sites, rebuilt with made-up content."""

import json
from datetime import UTC, datetime

import pytest

from jobradar.parsers import jsonld
from jobradar.parsers.base import ParseContext, ParseError

NOW = datetime(2026, 12, 25, tzinfo=UTC)
JOB = {
    "@type": "JobPosting", "title": "Data Engineer &amp; Analyst", "datePosted": "2026-12-01",
    "description": "<p>Build pipelines</p>", "employmentType": ["FULL_TIME", "PART_TIME"],
    "identifier": {"@type": "PropertyValue", "name": "Acme", "value": "R-17"},
    "hiringOrganization": {"@type": "Organization", "name": "Acme", "contactPoint": {"name": "Jane Roe"}},
    "applicationContact": {"name": "Jane Roe", "email": "jane@example.com"},
    "jobLocation": [
        {"@type": "Place", "address": {"addressLocality": "Vilnius", "addressCountry": "LT"}},
        {"@type": "Place", "address": {"addressLocality": "Riga", "addressCountry": {"name": "LV"}}},
    ],
    "baseSalary": {"currency": "EUR", "value": {"minValue": 3000, "maxValue": "4500", "unitText": "MONTH"}},
}


def ctx(page_type: str, url: str = "https://acme.example/jobs/17?utm_source=x", **meta: str) -> ParseContext:
    return ParseContext(url, page_type, "t", NOW, dict(meta))


def page(data: object, extra: str = "") -> bytes:
    return f'<html><script type="application/ld+json">{json.dumps(data)}</script>{extra}</html>'.encode()


@pytest.mark.parametrize("data", [JOB, [JOB], {"@graph": [{"@type": "WebPage"}, JOB]},
                                  {"@type": "ItemList", "itemListElement": [{"@type": "ListItem", "item": JOB}]},
                                  JOB | {"@type": ["JobPosting", "Thing"]}])
def test_detail_in_every_wrapping(data: object) -> None:
    (job,) = jsonld.parse(page(data), ctx("detail")).jobs
    assert job.title == "Data Engineer & Analyst"
    assert job.external_id == "/jobs/17"
    assert job.location_raw == "Vilnius, LT; Riga, LV"
    assert (job.salary_min, job.salary_max, job.salary_currency) == (3000, 4500, "EUR")
    assert job.published_at and job.published_at.date().isoformat() == "2026-12-01"


def test_hiring_contacts_are_never_read() -> None:
    (job,) = jsonld.parse(page(JOB), ctx("detail")).jobs
    assert "Roe" not in repr(job) and "jane@" not in repr(job)


def test_broken_json_is_repaired_or_skipped() -> None:
    raw = '{"@type":"JobPosting","title":"Cook","description":"line\nbreak",}'
    body = f'<script type="application/ld+json">{{nope</script><script type="application/ld+json">{raw}</script>'
    assert jsonld.parse(body.encode(), ctx("detail")).jobs[0].title == "Cook"


def test_detail_without_posting_is_an_error_not_an_empty_result() -> None:
    with pytest.raises(ParseError):
        jsonld.parse(b"<h1>Cook</h1>", ctx("detail"))


def test_listing_links_and_detail_share_the_id() -> None:
    body = b"""<a href="/about">About</a>
      <div><h3>Cook</h3><a href="/jobs/17?utm_medium=y#top">Read more</a></div>
      <a href="/jobs/18/">Driver</a><a href="?page=2">2</a>"""
    r = jsonld.parse(body, ctx("listing", "https://acme.example/jobs", link_re=r"https://acme\.example/jobs/[^/?]+/?"))
    assert [(j.external_id, j.title) for j in r.jobs] == [("/jobs/17", "Cook"), ("/jobs/18", "Driver")]
    assert r.next_urls == [("https://acme.example/jobs?page=2", "page"),
                           ("https://acme.example/jobs/17", "detail"), ("https://acme.example/jobs/18/", "detail")]
    (detail,) = jsonld.parse(page(JOB), ctx("detail", r.next_urls[1][0])).jobs
    assert (detail.external_id, detail.url) == (r.jobs[0].external_id, r.jobs[0].url)


def test_listing_without_links_is_an_error() -> None:
    with pytest.raises(ParseError):
        jsonld.parse(b"<p>new design</p>", ctx("listing", link_re="https://x/.*"))


def test_canonical_url() -> None:
    assert jsonld.canonical_url("HTTPS://Acme.example:443/a?utm_source=1&id=5#x") == "https://acme.example/a?id=5"


def test_site_country_only_from_national_domains() -> None:
    assert jsonld.site_country("https://www.acme.lt/karjera") == "LT"
    assert jsonld.site_country("https://jobs.acme.co.uk/") == "GB"
    assert jsonld.site_country("https://acme.eu/") is None


def test_same_site() -> None:
    assert jsonld.same_site("https://www.acme.lt/a", "https://jobs.acme.lt/b")
    assert not jsonld.same_site("https://acme.lt/a", "https://board.example/b")
