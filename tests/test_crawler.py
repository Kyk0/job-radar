"""The crawl engine against the local mock server."""

from __future__ import annotations

import asyncio
import itertools
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from typing import Any

import pytest

from jobradar.config import settings
from jobradar.crawler import engine
from jobradar.crawler.engine import Crawler, backoff, enqueue, retry_after_seconds
from jobradar.mockserver import MockConfig, MockServer, fault_of
from jobradar.pipeline import runs

from .conftest import add_source


async def crawl(pool: Any, reqs: list[dict[str, Any]], **kw: Any) -> int:
    run_id = await runs.get_run(pool, "live", "live:test")
    await enqueue(pool, run_id, reqs)
    await Crawler(pool, run_id, **{"default_interval": 0, "check_robots": False, **kw}).run()
    return run_id


def req(url: str, source_id: int, host: str = "h") -> dict[str, Any]:
    return {"source_id": source_id, "host_key": host, "url": url, "purpose": "feed"}


@pytest.fixture
def fast_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(engine, "backoff", lambda attempt: 0.05)
    monkeypatch.setattr(engine, "UNREACHABLE_TTL", 0.05)


def test_backoff_grows_with_jitter() -> None:
    for attempt, base in [(1, 2), (2, 8), (3, 32), (4, 128), (9, 300)]:
        values = [backoff(attempt) for _ in range(200)]
        assert base * 0.5 <= min(values) < max(values) <= base * 1.5


def test_retry_after_formats() -> None:
    assert retry_after_seconds("7") == 7
    soon = format_datetime(datetime.now(UTC) + timedelta(seconds=60), usegmt=True)
    assert 55 < (retry_after_seconds(soon) or 0) <= 60
    assert retry_after_seconds("Wed, 21 Oct 2015 07:28:00 GMT") == 0
    assert retry_after_seconds("soon") is None
    assert retry_after_seconds(None) is None


async def test_every_fault_is_retried_to_success(pool: Any, fast_retry: None) -> None:
    server = MockServer(MockConfig(rate_429=0.25, rate_500=0.25, rate_broken=0.25, retry_after=0))
    await server.start()
    source = await add_source(pool)
    paths = [f"/b/1/{n}" for n in range(60)]
    assert {fault_of(server.cfg, p) for p in paths} == {"429", "500", "broken", None}
    run_id = await crawl(pool, [req(server.base + p, source) for p in paths])
    await server.stop()
    assert await pool.fetchval("SELECT count(*) FROM requests WHERE status='done'") == 60
    assert await pool.fetchval("SELECT count(*) FROM captures WHERE run_id=$1", run_id) == 60
    faulty = sum(fault_of(server.cfg, p) is not None for p in paths)
    assert await pool.fetchval("SELECT count(*) FROM request_attempts") == 60 + faulty
    assert await pool.fetchval("SELECT count(*) FROM request_attempts WHERE error IS NOT NULL") == faulty
    assert server.agents == {settings.user_agent}


async def test_gives_up_after_max_attempts_but_not_on_404(pool: Any, mock: MockServer,
                                                         fast_retry: None) -> None:
    source = await add_source(pool)
    await crawl(pool, [req(mock.base + "/always/500", source), req(mock.base + "/always/404", source),
                       req(mock.base + "/always/403", source)])
    rows = {r["http_status"]: r for r in await pool.fetch("SELECT * FROM requests")}
    assert {r["status"] for r in rows.values()} == {"failed"}
    assert rows[500]["attempts"] == engine.MAX_ATTEMPTS
    assert rows[404]["attempts"] == rows[403]["attempts"] == 1


async def test_retry_after_is_obeyed(pool: Any, mock: MockServer, fast_retry: None) -> None:
    source = await add_source(pool)
    await crawl(pool, [req(mock.base + "/retry-after/2", source)], default_interval=0.1)
    a, b = await pool.fetch("SELECT * FROM request_attempts ORDER BY attempt")
    assert (a["http_status"], b["http_status"]) == (429, 200)
    assert (b["started_at"] - a["started_at"]).total_seconds() >= 2
    # The host is asked less often from now on.
    assert await pool.fetchval("SELECT interval_s FROM host_state WHERE host_key='h'") > 0.2


async def test_very_long_retry_after_ends_the_host_for_this_run(pool: Any, mock: MockServer,
                                                               fast_retry: None) -> None:
    source = await add_source(pool)
    # One at a time, so that the 429 is known before the next request is sent.
    await crawl(pool, [req(f"{mock.base}/retry-after/90000", source),
                       req(f"{mock.base}/b/1/1", source)],
                default_interval=0.3, per_host_inflight=1)
    assert mock.hits["/retry-after/90000"] == 1 and mock.hits["/b/1/1"] == 0
    assert await pool.fetchval("SELECT count(*) FROM requests WHERE status='failed'") == 2
    blocked = await pool.fetchval("SELECT blocked_until - now() FROM host_state WHERE host_key='h'")
    assert blocked > timedelta(hours=24)


async def test_broken_host_does_not_stop_others(pool: Any, mock: MockServer, fast_retry: None,
                                               monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(engine, "TOTAL_TIMEOUT", 1.0)
    source = await add_source(pool)
    bad = [req("http://127.0.0.1:1/refused", source, "refused"),
           req(mock.base + "/drip", source, "drip"),
           req("http://[bad", source, "malformed"),
           req("http://no-such-host.invalid/", source, "dns")]
    good = [req(f"{mock.base}/b/2/{n}", source, "good") for n in range(20)]
    await crawl(pool, bad + good)
    left = {r["host_key"]: r["status"] for r in await pool.fetch(
        "SELECT DISTINCT host_key, status FROM requests")}
    assert left == {"refused": "failed", "drip": "failed", "malformed": "failed", "dns": "failed",
                    "good": "done"}


async def test_malformed_url_with_robots_check_does_not_block_the_host(
        pool: Any, mock: MockServer, fast_retry: None) -> None:
    source = await add_source(pool)
    await crawl(pool, [req("http://[bad", source), req(mock.base + "/b/1/1", source)],
                check_robots=True)
    rows = await pool.fetch("SELECT status, error FROM requests ORDER BY id")
    assert [r["status"] for r in rows] == ["failed", "done"]
    assert rows[0]["error"].startswith("InvalidURL")


async def test_robots_rules(pool: Any, mock: MockServer) -> None:
    source = await add_source(pool)
    await crawl(pool, [req(mock.base + "/private/x", source), req(mock.base + "/b/1/1", source)],
                check_robots=True)
    rows = await pool.fetch("SELECT status, error FROM requests ORDER BY id")
    assert [tuple(r) for r in rows] == [("skipped", "robots.txt"), ("done", None)]
    assert mock.hits["/private/x"] == 0
    assert mock.hits["/robots.txt"] == 1


async def test_robots_outage_is_a_failure_not_a_refusal(pool: Any, fast_retry: None) -> None:
    """A site whose robots.txt times out once must not be dropped as 'forbidden'."""
    source = await add_source(pool)
    await crawl(pool, [req("http://127.0.0.1:1/x", source)], check_robots=True)
    row = await pool.fetchrow("SELECT status, error, attempts FROM requests")
    assert row["status"] == "failed" and "robots.txt: no" in row["error"]
    assert row["attempts"] == engine.ROBOTS_ATTEMPTS


async def test_rate_limit_is_per_host(pool: Any, mock: MockServer) -> None:
    source = await add_source(pool)
    reqs = [req(f"{mock.base}/b/{h}/{n}", source, f"host{h}") for h in (1, 2) for n in range(5)]
    await crawl(pool, reqs, default_interval=0.4)
    for h in ("1", "2"):
        gaps = [b - a for a, b in itertools.pairwise(mock.times[h])]
        # A sleep may end a little late, so single gaps jitter; the average may not be shorter.
        assert min(gaps) > 0.3 and sum(gaps) >= 4 * 0.4 - 0.1
    # Both hosts ran at the same time.
    assert mock.times["2"][0] < mock.times["1"][-1] and mock.times["1"][0] < mock.times["2"][-1]


async def test_recover_does_not_charge_an_attempt(pool: Any, mock: MockServer) -> None:
    source = await add_source(pool)
    run_id = await runs.get_run(pool, "live", "live:test")
    await enqueue(pool, run_id, [req(mock.base + "/b/1/1", source)])
    crawler = Crawler(pool, run_id, default_interval=0, check_robots=False)
    assert len(await crawler._claim("h")) == 1  # leased, then the process "dies"
    await crawl(pool, [])
    row = await pool.fetchrow("SELECT status, attempts FROM requests")
    assert tuple(row) == ("done", 1)


async def test_enqueue_twice_adds_nothing(pool: Any) -> None:
    source = await add_source(pool)
    run_id = await runs.get_run(pool, "live", "live:test")
    assert await runs.get_run(pool, "live", "live:test") == run_id
    assert await enqueue(pool, run_id, [req("http://x/1", source)]) == 1
    assert await enqueue(pool, run_id, [req("http://x/1", source), req("http://x/2", source)]) == 1


async def test_redirect_target_robots_are_obeyed(pool: Any, mock: MockServer) -> None:
    """The first site allows us, but sends us to a page that another site forbids."""
    async def redirect(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        line = await reader.readline()
        if b"robots.txt" in line:
            writer.write(b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
        else:
            writer.write(f"HTTP/1.1 302 Found\r\nLocation: {mock.base}/private/x\r\n"
                         "Content-Length: 0\r\nConnection: close\r\n\r\n".encode())
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(redirect, "127.0.0.1", 0)
    async with server:
        port = server.sockets[0].getsockname()[1]
        await crawl(pool, [req(f"http://127.0.0.1:{port}/go", await add_source(pool))], check_robots=True)
    row = await pool.fetchrow("SELECT status, error, attempts FROM requests")
    assert row["status"] == "failed" and "forbids the redirect" in row["error"]
    assert row["attempts"] == 1 and mock.hits["/private/x"] == 0
