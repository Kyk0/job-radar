"""Archive parsers on small cuts of real archived pages (tests/fixtures/archive)."""

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from jobradar.archive.html_parsers import PARSERS
from jobradar.parsers.base import ParseContext, ParseError, ParseResult

FIXTURES = Path(__file__).parent / "fixtures" / "archive"


def run(kind: str, name: str, url: str = "https://example.org/", page_type: str = "listing",
        token: str = "acme", **meta: Any) -> ParseResult:
    ctx = ParseContext(url, page_type, token, datetime(2026, 10, 1, tzinfo=UTC), meta)
    return PARSERS[f"archive_{kind}"]((FIXTURES / name).read_bytes(), ctx)


def test_greenhouse_listing_uses_the_id_of_the_live_feed() -> None:
    r = run("greenhouse", "greenhouse_listing.html")
    assert (r.complete, r.expected_count, len(r.jobs)) == (True, 3, 3)
    job = r.jobs[0]
    assert (job.external_id, job.title) == ("5267101008", "Customer Education Lead")
    assert job.published_at and job.published_at.date().isoformat() == "2026-06-18"
    assert job.description_html is None  # no text on newer pages: unknown, not empty


def test_greenhouse_older_listing_has_the_text() -> None:
    r = run("greenhouse", "greenhouse_listing_with_text.html")
    assert r.complete and (r.jobs[0].description_html or "").startswith("<h2>")


def test_first_page_of_many_is_not_complete() -> None:
    r = run("greenhouse", "greenhouse_listing_paginated.html")
    assert (r.complete, r.expected_count, len(r.jobs)) == (False, 225, 3)
    assert not run("teamtailor", "teamtailor_listing_paginated.html").complete


def test_page_cut_by_the_archive_is_not_complete() -> None:
    assert not run("greenhouse", "greenhouse_listing.html", truncated="length").complete


def test_greenhouse_detail_joins_the_parts_of_the_text() -> None:
    r = run("greenhouse", "greenhouse_detail.html", "https://job-boards.eu.greenhouse.io/x/jobs/4823741101?a=1",
            "detail")
    assert not r.complete
    assert r.jobs[0].external_id == "4823741101" and len(r.jobs[0].description_html or "") == 600


def test_ashby() -> None:
    r = run("ashby", "ashby_listing.html")
    assert r.complete and len(r.jobs) == 3 and r.company_name == "Centari"
    assert r.jobs[0].external_id == "1720b7ac-98ec-4e19-9291-2671126dc871"
    assert r.jobs[0].location_raw == "NYC Office"
    with pytest.raises(ParseError):  # a shell without data must never look like "no jobs"
        run("ashby", "ashby_detail_shell.html")


def test_recruitee_takes_the_public_id_and_the_text() -> None:
    r = run("recruitee", "recruitee_page.html")
    assert r.complete and len(r.jobs) == 2
    job = r.jobs[0]
    assert job.external_id == "2308643"  # externalId, not the page internal id 1733530
    assert job.url == "https://acme.recruitee.com/o/bim-modelleur-elektrotechniek"
    assert job.description_html and job.workplace == "hybrid"


def test_personio_complete_only_if_the_counts_agree() -> None:
    r = run("personio", "personio_listing.html", token="acme.jobs.personio.de")
    assert (r.complete, r.expected_count, len(r.jobs)) == (True, 3, 3)
    assert (r.jobs[0].external_id, r.jobs[0].location_raw) == ("2484192", "Köln, Remote")
    body = (FIXTURES / "personio_listing.html").read_bytes().replace(b">3</span></div>", b">4</span></div>")
    ctx = ParseContext("https://x/", "listing", "x", datetime(2026, 10, 1, tzinfo=UTC))
    assert not PARSERS["archive_personio"](body, ctx).complete


def test_teamtailor_and_lever() -> None:
    r = run("teamtailor", "teamtailor_listing.html")
    assert r.complete and [j.external_id for j in r.jobs][:1] == ["6989207"]
    assert r.jobs[0].title == "Senior BI Engineer (H/F)" and r.jobs[0].location_raw == "Toulouse"
    r = run("lever_eu", "lever_listing.html")
    assert r.complete and len(r.jobs) == 3
    assert r.jobs[0].external_id == "8d1a1bfe-9f81-4363-9ad3-6f3722294c7f"
    assert (r.jobs[0].location_raw, r.jobs[0].workplace) == ("Paris", "remote")


def test_detail_page_with_schema_org_data() -> None:
    r = run("personio", "jsonld_detail.html", "https://x.jobs.personio.de/job/2879375", "detail")
    assert r.jobs[0].external_id == "2879375" and r.jobs[0].description_html
    assert r.jobs[0].published_at and r.jobs[0].published_at.year == 2026


def test_personio_older_layout_reads_the_tab_with_all_jobs() -> None:
    r = run("personio", "personio_listing_old.html", "https://x.jobs.personio.de/")
    assert r.complete and [j.external_id for j in r.jobs] == ["2537313", "2364912", "2451858"]
    assert (r.jobs[0].location_raw, r.jobs[0].department) == ("Wien", "Customer Marketing")
