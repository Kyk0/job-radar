"""The archive loader against a fake Common Crawl: no network, simulated records."""

import gzip
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import asyncpg
import httpx
import pytest

from jobradar.archive import loader as L
from jobradar.crawler.engine import enqueue
from jobradar.pipeline import runs

from .conftest import add_source

FIXTURE = Path(__file__).parent / "fixtures" / "archive" / "greenhouse_listing.html"
PAGED = FIXTURE.with_name("greenhouse_listing_paginated.html")


def record(body: bytes, date: str = "2026-03-01T10:20:30Z", url: str = "https://job-boards.greenhouse.io/acme",
           status: str = "200 OK") -> bytes:
    http = f"HTTP/1.1 {status}\r\nContent-Type: text/html\r\n\r\n".encode() + body
    head = (f"WARC/1.0\r\nWARC-Type: response\r\nWARC-Date: {date}\r\nWARC-Target-URI: {url}\r\n"
            f"WARC-Record-ID: <urn:uuid:01a13c9d-6721-7991-abb4-0a41a4fbd637>\r\n"
            f"Content-Type: application/http; msgtype=response\r\nContent-Length: {len(http)}\r\n\r\n")
    return gzip.compress(head.encode() + http + b"\r\n\r\n")


def page(crawl: str = "CC-MAIN-2026-10", kind: str = "greenhouse", token: str = "acme",
         url: str = "https://job-boards.greenhouse.io/acme", page_type: str = "listing", ts: str = "1",
         offset: int = 100, length: int = 10) -> L.Page:
    return L.Page(kind, token, page_type, "", url, ts, f"{crawl}.warc.gz", offset, length, crawl)


def test_record_keeps_the_archive_date() -> None:
    r = L.read_record(record(b"hello"))
    assert (r.body, r.captured_at) == (b"hello", datetime(2026, 3, 1, 10, 20, 30, tzinfo=UTC))
    with pytest.raises(ValueError):
        L.read_record(record(b"gone", status="404 Not Found"))


def test_spread_takes_both_ends() -> None:
    assert L.spread(list("gfedcba"), 3) == ["a", "d", "g"]
    assert L.spread(["b", "a"], 3) == ["a", "b"]


def test_only_pages_that_can_be_a_full_list_are_used() -> None:
    def rank(kind: str, url: str, page_type: str = "listing") -> int | None:
        return L.listing_rank(page(kind=kind, url=url, page_type=page_type))

    assert rank("personio", "https://x.jobs.personio.de/") == 2
    assert rank("personio", "https://x.jobs.personio.de/?language=en") is None
    assert rank("teamtailor", "https://x.teamtailor.com/en/jobs") is None
    assert rank("greenhouse", "https://boards.greenhouse.io/embed/job_board?for=x") is None
    assert rank("greenhouse", "https://boards-api.greenhouse.io/v1/boards/x/jobs", "feed") == 3
    assert rank("greenhouse", "https://job-boards.greenhouse.io/x/jobs/1", "detail") is None
    assert rank("recruitee", "https://x.recruitee.com/o/job", "detail") == 1


def test_plan_joins_both_personio_addresses_and_needs_three_crawls() -> None:
    crawls = ["CC-1", "CC-2", "CC-3"]
    pages = [page(c, "personio", f"acme.{tld}", f"https://acme.jobs.personio.{tld}/")
             for c, tld in zip(crawls, ["de", "com", "de"], strict=True)]
    pages += [page(c, token="two") for c in crawls[:2]]
    sources = {L.token_key("personio", "acme.de"): 7, L.token_key("greenhouse", "two"): 8}
    result = L.plan(pages, sources, 8)
    assert [(sid, [p.crawl for p in chosen]) for sid, chosen in result] == [(7, ["CC-3", "CC-2", "CC-1"])]


def fake(pool: asyncpg.Pool, answer: Callable[[httpx.Request], httpx.Response],
         limit: int | None = None) -> L.Loader:
    ld = L.Loader(pool, max_records=limit)
    ld.client = httpx.AsyncClient(transport=httpx.MockTransport(answer))
    return ld


async def test_load_resume_and_leave_the_live_run_alone(pool: asyncpg.Pool) -> None:
    # interval 0 because nothing real is contacted
    await pool.execute("INSERT INTO host_state(host_key, interval_s) VALUES ($1, 0)", L.HOST)
    sid = await add_source(pool)
    live = await runs.get_run(pool, "live", "live:test")
    await enqueue(pool, live, [{"source_id": sid, "host_key": "x", "url": "https://x/"}])
    dates = {f"CC-{n}": f"2026-0{n}-01T00:00:00Z" for n in (1, 2, 3)}
    records = {c: record(FIXTURE.read_bytes(), d) for c, d in dates.items()}
    seen: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        crawl = request.url.path.strip("/").removesuffix(".warc.gz")
        seen.append(crawl)
        first, last = map(int, request.headers["range"].removeprefix("bytes=").split("-"))
        assert first == 100 and last == 99 + len(records[crawl])
        if seen.count("CC-2") == 1 and crawl == "CC-2":
            return httpx.Response(500)
        return httpx.Response(206, content=records[crawl])

    wanted = [(sid, page(c, length=len(records[c]))) for c in dates]
    first = fake(pool, answer, limit=1)
    await first.open_runs()
    await first.work([wanted])
    assert first.fetched == 1  # stopped early, the rest waits in the queue
    await pool.execute("UPDATE requests SET status='leased' WHERE status='pending' AND purpose='archive'")

    second = fake(pool, answer)
    assert await second.open_runs() == 2
    await pool.execute("UPDATE requests SET next_attempt_at=now()")
    await second.work([wanted])
    assert second.fetched == 2 and sorted(seen) == ["CC-1", "CC-2", "CC-2", "CC-3"]
    third = fake(pool, answer)
    await third.open_runs()
    await third.work([wanted])
    assert third.fetched == 0

    assert await pool.fetchval("SELECT status FROM requests WHERE run_id=$1", live) == "pending"
    await L.finish_runs(pool)
    ended = "SELECT array_agg(finished_at ORDER BY id) FROM runs WHERE kind='archive' AND status='done'"
    before = await pool.fetchval(ended)
    await L.finish_runs(pool)
    assert len(before) == 3 and before == await pool.fetchval(ended)  # finished runs keep their time
    extra = page("CC-1", length=1, offset=5)
    await third.add([(sid, extra)])
    assert await pool.fetchval("SELECT status FROM runs WHERE run_key='archive:CC-1'") == "running"
    await pool.execute("DELETE FROM requests WHERE url=$1", extra.record_url)
    rows = await pool.fetch("SELECT (captured_at AT TIME ZONE 'UTC')::date::text, parse_status, origin "
                            "FROM captures ORDER BY 1")
    assert [tuple(r) for r in rows] == [(f"2026-0{n}-01", "ok", "archive") for n in (1, 2, 3)]
    assert await L.finalize(pool) == 3
    assert await pool.fetchval("SELECT bool_and(complete AND job_count=3) FROM source_snapshots")
    assert await pool.fetchval("SELECT count(*) FROM jobs WHERE is_open OR seen_live") == 0


async def test_other_pages_of_a_paginated_board_are_skipped(pool: asyncpg.Pool) -> None:
    await pool.execute("INSERT INTO host_state(host_key, interval_s) VALUES ($1, 0)", L.HOST)
    sid = await add_source(pool)
    data = record(PAGED.read_bytes())
    ld = fake(pool, lambda r: httpx.Response(206, content=data), limit=1)
    await ld.work([[(sid, page("CC-1", length=len(data)))]])
    ld = fake(pool, lambda r: httpx.Response(206, content=data))
    await ld.open_runs()
    await ld.work([[(sid, page("CC-2", length=len(data)))]])
    assert ld.fetched == 0
    reason = await pool.fetchval("SELECT error FROM requests WHERE status='skipped'")
    assert reason == "listing is not complete"
    await L.finalize(pool)
    assert not await pool.fetchval("SELECT bool_or(complete) FROM source_snapshots")
