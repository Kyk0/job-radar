"""Captures to tables: repeatable, newest wins, and careful about closing jobs."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from jobradar import rawstore
from jobradar.crawler.engine import Crawler, enqueue
from jobradar.pipeline import parse, runs
from jobradar.pipeline.mirrors import drop_mirrors
from jobradar.pipeline.parse import parse_pending

from .conftest import add_source

DAY1 = datetime(2026, 12, 20, 12, tzinfo=UTC)
TEXT = "We look for a person who builds and runs our data services with care and good tests. " * 3


def board(ids: list[int], title: str = "Engineer", total: int | None = None, text: str = TEXT) -> bytes:
    return json.dumps({"jobs": [
        {"id": i, "title": f"{title} {i}", "absolute_url": f"http://x.test/{i}",
         "location": {"name": "Vilnius, Lithuania"}, "content": text} for i in ids],
        "meta": {"total": len(ids) if total is None else total}}).encode()


async def capture(pool: Any, source: int, body: bytes, at: datetime, run_key: str | None = None,
                  origin: str = "live", status: str = "done", http: int = 200,
                  purpose: str = "feed", url: str = "http://x.test/feed") -> int | None:
    """What the crawler (or the archive loader) leaves behind for one response."""
    run_id = req_id = None
    if run_key:
        run_id = await runs.get_run(pool, "live", run_key)
        await enqueue(pool, run_id, [{"source_id": source, "host_key": "h", "url": url,
                                      "purpose": purpose}])
        req_id = await pool.fetchval(
            "UPDATE requests SET status=$3, http_status=$4, finished_at=now() "
            "WHERE run_id=$1 AND url=$2 RETURNING id", run_id, url, status, http)
        if status != "done":
            return run_id
    await pool.execute(
        "INSERT INTO captures(source_id, run_id, request_id, origin, archive_name, page_type, url, "
        "captured_at, sha256, bytes) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10)",
        source, run_id, req_id, origin, "T" if origin == "archive" else None, purpose, url, at,
        rawstore.save(body), len(body))
    await parse_pending(pool, workers=1)
    return run_id


async def table_state(pool: Any) -> list[Any]:
    return [await pool.fetch(q) for q in (
        "SELECT to_jsonb(j) - 'tsv' FROM jobs j ORDER BY id",
        "SELECT * FROM job_snapshots ORDER BY 1,2,3",
        "SELECT * FROM source_snapshots ORDER BY 1,2,3")]


async def open_ids(pool: Any) -> list[str]:
    return [r[0] for r in await pool.fetch("SELECT external_id FROM jobs WHERE is_open ORDER BY 1")]


async def test_parsing_and_finalizing_twice_changes_nothing(pool: Any) -> None:
    source = await add_source(pool)
    run_id = await capture(pool, source, board([1, 2, 3]), DAY1, "live:a")
    await runs.finalize_sources(pool, run_id or 0)
    before = await table_state(pool)
    assert [len(t) for t in before] == [3, 3, 1]
    await pool.execute("UPDATE captures SET parse_status='pending'")
    assert (await parse_pending(pool, workers=1))["jobs"] == 3
    await runs.finalize_sources(pool, run_id or 0)
    assert await table_state(pool) == before


async def test_older_archive_copy_does_not_overwrite_newer_data(pool: Any) -> None:
    source = await add_source(pool)
    await capture(pool, source, board([1], "New title"), DAY1, "live:a")
    await capture(pool, source, board([1, 2], "Old title"), DAY1 - timedelta(days=90), origin="archive")
    one, two = await pool.fetch("SELECT * FROM jobs ORDER BY external_id")
    assert one["title"] == "New title 1" and one["is_open"]
    assert one["first_seen_at"] == DAY1 - timedelta(days=90) and one["last_seen_at"] == DAY1
    # A job known only from an archive is never shown as open.
    assert two["title"] == "Old title 2" and not two["is_open"] and not two["seen_live"]


async def test_older_copy_fills_gaps(pool: Any) -> None:
    source = await add_source(pool)
    await capture(pool, source, board([1], text=""), DAY1, "live:a")
    await capture(pool, source, board([1], text=TEXT + " Python"), DAY1 - timedelta(days=9), origin="archive")
    job = await pool.fetchrow("SELECT * FROM jobs")
    assert "Python" in job["description"] and job["skills"] == ["python"]


async def test_missing_job_is_closed_and_can_come_back(pool: Any) -> None:
    source = await add_source(pool)
    for n, ids in enumerate([[1, 2], [1], [1, 2]]):
        run_id = await capture(pool, source, board(ids), DAY1 + timedelta(days=n), f"live:{n}")
        closed = await runs.finalize_sources(pool, run_id or 0)
        assert closed["closed"] == (n == 1)
        assert await open_ids(pool) == [str(i) for i in ids]
    assert await pool.fetchval("SELECT count(*) FROM jobs WHERE closed_at IS NOT NULL") == 0


async def test_incomplete_listing_closes_nothing(pool: Any) -> None:
    source = await add_source(pool)
    await runs.finalize_sources(pool, await capture(pool, source, board([1, 2]), DAY1, "live:0") or 0)
    later = DAY1 + timedelta(days=1)
    # The page claims more jobs than it shows.
    run_id = await capture(pool, source, board([1], total=9), later, "live:1")
    assert (await runs.finalize_sources(pool, run_id or 0))["closed"] == 0
    # The first page worked, the second one failed.
    run_id = await capture(pool, source, board([1]), later + timedelta(days=1), "live:2")
    await capture(pool, source, b"", later, "live:2", status="failed", http=500, url="http://x.test/2")
    assert (await runs.finalize_sources(pool, run_id or 0))["closed"] == 0
    # The listing worked, a job page failed: that job is unknown, not gone.
    run_id = await capture(pool, source, board([1]), later + timedelta(days=2), "live:3")
    await capture(pool, source, b"", later, "live:3", status="failed", http=500, purpose="detail",
                  url="http://x.test/job")
    assert (await runs.finalize_sources(pool, run_id or 0))["closed"] == 0
    assert await open_ids(pool) == ["1", "2"]


async def test_big_drop_is_not_trusted(pool: Any) -> None:
    source = await add_source(pool)
    await runs.finalize_sources(
        pool, await capture(pool, source, board(list(range(30))), DAY1, "live:0") or 0)
    run_id = await capture(pool, source, board([1]), DAY1 + timedelta(days=1), "live:1")
    assert (await runs.finalize_sources(pool, run_id or 0))["closed"] == 0
    assert len(await open_ids(pool)) == 30


async def test_two_runs_on_one_day_do_not_close_each_others_jobs(pool: Any) -> None:
    """A run that starts before midnight UTC and the next daily run can capture on the same day."""
    source = await add_source(pool)
    first = await capture(pool, source, board([1, 2]), DAY1, "live:a") or 0
    await runs.finalize_sources(pool, first)
    second = await capture(pool, source, board([1, 2]), DAY1 + timedelta(hours=3), "live:b") or 0
    assert (await runs.finalize_sources(pool, second))["closed"] == 0
    assert await pool.fetchval("SELECT job_count FROM source_snapshots") == 2
    # Finalizing the older run again must not undo the newer one.
    assert (await runs.finalize_sources(pool, first))["closed"] == 0
    assert await pool.fetchval("SELECT run_id FROM source_snapshots") == second
    assert await open_ids(pool) == ["1", "2"]


async def test_unreadable_answer_is_an_error_and_closes_nothing(pool: Any) -> None:
    source = await add_source(pool)
    await runs.finalize_sources(pool, await capture(pool, source, board([1]), DAY1, "live:0") or 0)
    run_id = await capture(pool, source, b"<html>maintenance</html>", DAY1 + timedelta(days=1), "live:1")
    await runs.finalize_sources(pool, run_id or 0)
    assert await pool.fetchval("SELECT count(*) FROM captures WHERE parse_status='error'") == 1
    assert await open_ids(pool) == ["1"]


async def test_source_status_after_a_run(pool: Any) -> None:
    async def outcome(token: str, status: str, http: int | None, error: str | None) -> str:
        source = await add_source(pool, token=token)
        run_id = await runs.get_run(pool, "live", f"live:{token}")
        await enqueue(pool, run_id, [{"source_id": source, "host_key": "h", "url": "http://x.test/" + token}])
        await pool.execute("UPDATE requests SET status=$2, http_status=$3, error=$4 WHERE run_id=$1",
                           run_id, status, http, error)
        await runs.finalize_sources(pool, run_id)
        return str(await pool.fetchval("SELECT status FROM sources WHERE id=$1", source))

    assert await outcome("gone", "failed", 404, "HTTP 404") == "dead"
    assert await outcome("robots", "skipped", None, "robots.txt") == "blocked"
    assert await outcome("forbidden", "failed", 403, "HTTP 403") == "blocked"
    # Our own time limit or a bad day of the site says nothing about the site.
    assert await outcome("late", "skipped", None, "time budget") == "candidate"
    assert await outcome("flaky", "failed", 503, "HTTP 503") == "candidate"


async def test_skip_rest_leaves_finished_work_alone(pool: Any) -> None:
    source = await add_source(pool)
    run_id = await runs.get_run(pool, "live", "live:x")
    await enqueue(pool, run_id, [{"source_id": source, "host_key": "h", "url": f"http://x.test/{n}"}
                                 for n in range(4)])
    await pool.execute("UPDATE requests SET status='done' WHERE url LIKE '%/0'")
    await pool.execute("UPDATE requests SET status='leased' WHERE url LIKE '%/1'")
    assert await runs.skip_rest(pool, run_id) == 3
    stats = await runs.finish_run(pool, run_id)
    assert (stats["done"], stats["skipped"], stats["left"]) == (1, 3, 0)


async def test_one_slowdown_per_burst_of_429(pool: Any) -> None:
    async def interval() -> float:
        return float(await pool.fetchval("SELECT interval_s FROM host_state WHERE host_key='h'"))

    await pool.execute("INSERT INTO host_state(host_key, interval_s) VALUES ('h', 1)")
    async with pool.acquire() as c:
        for _ in range(4):  # four requests were in flight when the limit hit
            await Crawler._host_error(c, "h", 429, None)
        assert abs(await interval() - 1.6) < 1e-6
        assert await pool.fetchval("SELECT blocked_until > now() FROM host_state")
        await pool.execute("UPDATE host_state SET blocked_until = now() - interval '1 second'")
        await Crawler._host_error(c, "h", 429, None)
        assert abs(await interval() - 2.5) < 1e-6
        await Crawler._host_error(c, "h", 503, None)
        assert abs(await interval() - 2.5) < 1e-6  # an error is not a request to slow down


def recruitee(ids: list[int]) -> bytes:
    return json.dumps({"offers": [{"id": i, "careers_url": f"http://x.test/{i}", "title": f"Job {i}"}
                                  for i in ids]}).encode()


async def test_mirror_board_is_dropped_and_stays_dropped(pool: Any) -> None:
    big = await add_source(pool, "recruitee", "acme")
    small = await add_source(pool, "recruitee", "acme-old")
    other = await add_source(pool, "recruitee", "other")
    overlap = await add_source(pool, "recruitee", "overlap")
    run_id = 0
    for source, ids in [(big, [1, 2, 3]), (small, [1, 2]), (other, [7, 8]), (overlap, [3, 9])]:
        run_id = await capture(pool, source, recruitee(ids), DAY1, "live:m",
                               url=f"http://x.test/{source}") or 0
    assert await drop_mirrors(pool) == {"mirrors": 1, "copies_deleted": 2}
    await runs.finalize_sources(pool, run_id)
    status = {r["id"]: r["status"] for r in await pool.fetch("SELECT id, status FROM sources")}
    assert status == {big: "active", small: "disabled", other: "active", overlap: "active"}
    assert await drop_mirrors(pool) == {"mirrors": 0, "copies_deleted": 0}
    assert await pool.fetchval("SELECT count(*) FROM source_snapshots WHERE source_id=$1", small) == 0


async def test_equal_boards_keep_the_older_source(pool: Any) -> None:
    a, b = [await add_source(pool, "recruitee", t) for t in ("a", "b")]
    for s in (a, b):
        await capture(pool, s, recruitee([1, 2]), DAY1, "live:m", url=f"http://x.test/{s}")
    await drop_mirrors(pool)
    assert await pool.fetchval("SELECT array_agg(DISTINCT source_id) FROM jobs") == [a]


async def test_two_spellings_of_one_ashby_board_count_once(pool: Any) -> None:
    a, b = [await add_source(pool, "ashby", t) for t in ("Acme", "acme")]
    for s in (a, b):
        await pool.execute(
            "INSERT INTO jobs(source_id, external_id, title, title_norm, url, is_open, seen_live, "
            "first_seen_at, last_seen_at) VALUES ($1,'u1','Cook','cook','http://x.test/1',true,true,now(),now())", s)
    assert await drop_mirrors(pool) == {"mirrors": 1, "copies_deleted": 1}
    assert await pool.fetchval("SELECT array_agg(source_id) FROM jobs") == [a]


async def test_data_the_database_refuses_becomes_an_error(pool: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """One bad capture must neither stop the others nor keep the parser running forever."""
    source = await add_source(pool)
    real = parse.store_result

    async def refuse(p: Any, cap: Any, res: dict[str, Any]) -> None:
        if cap["url"] == "http://x.test/bad" and res["status"] == "ok":
            await p.execute("SELECT 'x'::int")
        await real(p, cap, res)

    monkeypatch.setattr(parse, "store_result", refuse)
    async with asyncio.timeout(60):
        await capture(pool, source, board([1]), DAY1, "live:a", url="http://x.test/bad")
        await capture(pool, source, board([2]), DAY1, "live:a", url="http://x.test/good")
    status = {r["url"][-4:]: r["parse_status"] for r in await pool.fetch("SELECT * FROM captures")}
    assert status == {"/bad": "error", "good": "ok"}


async def test_many_captures_in_several_batches(pool: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(parse, "PARSE_BATCH", 10)
    source = await add_source(pool)
    for n in range(45):
        await pool.execute(
            "INSERT INTO captures(source_id, origin, page_type, url, captured_at, sha256, bytes) "
            "VALUES ($1,'live','feed',$2,$3,$4,1)", source, f"http://x.test/{n}", DAY1, rawstore.save(board([n])))
    assert await parse_pending(pool, workers=2) == {"ok": 45, "empty": 0, "error": 0, "jobs": 45}
