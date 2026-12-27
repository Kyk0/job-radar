"""Bugs found by an independent review on 27 December 2026. Each test failed before its fix."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from jobradar.crawler.engine import MAX_ATTEMPTS, Crawler
from jobradar.crawler.robots import only_rules
from jobradar.pipeline import dedupe, runs

from .conftest import add_source
from .test_crawler import crawl, fast_retry, req  # noqa: F401
from .test_dedupe import add_job, pairs, words
from .test_loading import DAY1, board, capture, open_ids


@asynccontextmanager
async def site(answers: dict[str, bytes]) -> AsyncIterator[str]:
    """A tiny server: path -> raw answer head and body."""
    async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        path = (await reader.readline()).split()[1].decode()
        writer.write(answers.get(path, b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"))
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(serve, "127.0.0.1", 0)
    async with server:
        yield f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}"


def moved(to: str) -> bytes:
    return f"HTTP/1.1 302 Found\r\nLocation: {to}\r\nContent-Length: 0\r\nConnection: close\r\n\r\n".encode()


OK = b"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nContent-Length: 9\r\nConnection: close\r\n\r\n<p>hi</p>"


async def test_robots_redirect_on_the_same_host_does_not_hang(pool: Any) -> None:
    async with site({"/robots.txt": moved("/login"), "/login": OK, "/jobs": OK}) as base:
        await asyncio.wait_for(crawl(pool, [req(base + "/jobs", await add_source(pool))], check_robots=True), 20)
    assert await pool.fetchval("SELECT status FROM requests") == "done"


async def test_a_redirect_takes_a_time_slot_too(pool: Any) -> None:
    async with site({"/a": moved("/b"), "/b": OK}) as base:
        t0 = asyncio.get_running_loop().time()
        await crawl(pool, [req(base + "/a", await add_source(pool))], check_robots=True, default_interval=1.0)
        # robots.txt, /a and /b: three requests to one host, so at least two waits.
        assert asyncio.get_running_loop().time() - t0 >= 1.9
    assert await pool.fetchval("SELECT status FROM requests") == "done"


async def test_an_error_after_the_download_ends_after_the_usual_tries(
        pool: Any, fast_retry: None, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    async def broken(*_: Any) -> None:
        raise RuntimeError("bug")

    monkeypatch.setattr(Crawler, "_finish_ok", broken)
    async with site({"/jobs": OK}) as base:
        await asyncio.wait_for(crawl(pool, [req(base + "/jobs", await add_source(pool))]), 30)
    row = await pool.fetchrow("SELECT status, attempts, error FROM requests")
    assert (row["status"], row["attempts"]) == ("failed", MAX_ATTEMPTS) and "RuntimeError" in row["error"]


async def test_jobs_of_a_vanished_board_are_closed(pool: Any) -> None:
    source = await add_source(pool)
    run_id = await capture(pool, source, board([1, 2]), DAY1, "live:0")
    await runs.finalize_sources(pool, run_id or 0)
    for day in range(1, 4):
        assert await open_ids(pool) == ["1", "2"]  # one bad day proves nothing
        run_id = await capture(pool, source, b"", DAY1, f"live:{day}", status="failed", http=404)
        await runs.finalize_sources(pool, run_id or 0)
        await runs.finish_run(pool, run_id or 0)
    assert await pool.fetchval("SELECT status FROM sources") == "dead"
    assert await open_ids(pool) == [] and await pool.fetchval("SELECT count(closed_at) FROM jobs") == 2


async def test_a_sudden_small_list_must_hold_for_three_days(pool: Any) -> None:
    source = await add_source(pool)
    left = []
    for day, ids in enumerate([list(range(100)), *[list(range(5))] * 3]):
        run_id = await capture(pool, source, board(ids), DAY1 + timedelta(days=day), f"live:{day}")
        await runs.finalize_sources(pool, run_id or 0)
        left.append(len(await open_ids(pool)))
    assert left == [100, 100, 100, 5]


async def test_new_boards_get_a_turn_on_a_slow_host(pool: Any) -> None:
    for i in range(6):
        s = await add_source(pool, "workable", f"b{i}")
        if i < 4:
            await pool.execute("UPDATE sources SET status='active', last_ok_at=$2 WHERE id=$1", s,
                               datetime(2026, 12, 20 - i, tzinfo=UTC))
    await runs.enqueue_live(pool, await runs.get_run(pool, "live", "live:turns"), 4)
    first = [r[0] for r in await pool.fetch(
        "SELECT s.token FROM requests q JOIN sources s ON s.id=q.source_id ORDER BY q.id")]
    assert sorted(first) == ["b2", "b3", "b4", "b5"]  # two new ones and the two longest unread


async def test_two_requisition_ids_on_one_board_are_two_jobs(pool: Any) -> None:
    s = await add_source(pool)
    ids = [await add_job(pool, s, words("same")) for _ in range(3)]
    for job, requisition in zip(ids, ["A", "A", "B"], strict=True):
        await pool.execute("UPDATE jobs SET requisition_id=$2 WHERE id=$1", job, requisition)
    await dedupe.run(pool)
    assert {p[:2] for p in await pairs(pool)} == {(ids[0], ids[1])}


def test_byte_order_mark_does_not_hide_the_first_robots_line() -> None:
    assert only_rules("\ufeffUser-agent: *\nDisallow: /x").startswith("User-agent: *")
