"""Kill the real command line crawler with SIGKILL and prove that nothing is lost or repeated."""

from __future__ import annotations

import asyncio
import os
import signal
import sys
from typing import Any

from jobradar.crawler.engine import enqueue
from jobradar.mockserver import MockConfig, MockServer, job_ids
from jobradar.pipeline import runs

from .conftest import add_source

HOSTS, PAGES, JOBS = 40, 8, 3


async def start_fetch() -> asyncio.subprocess.Process:
    # --resume-only: work on what is queued and never on real sources.
    return await asyncio.create_subprocess_exec(
        sys.executable, "-m", "jobradar.cli", "fetch", "--resume-only", "--run-key", "live:crash",
        "--workers", "2", start_new_session=True, env=os.environ.copy(),
        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)


async def kill_when_done(pool: Any, target: int) -> None:
    proc = await start_fetch()
    async with asyncio.timeout(60):
        while await pool.fetchval("SELECT count(*) FROM requests WHERE status='done'") < target:
            assert proc.returncode is None, "the crawler ended by itself"
            await asyncio.sleep(0.02)
    os.killpg(proc.pid, signal.SIGKILL)  # the whole process group, like a power cut
    assert await proc.wait() == -signal.SIGKILL


async def test_sigkill_twice_then_resume(pool: Any) -> None:
    server = MockServer(MockConfig(jobs_per_page=JOBS, latency=0.2, rate_500=0.05))
    await server.start()
    run_id = await runs.get_run(pool, "live", "live:crash")
    reqs = []
    for h in range(1, HOSTS + 1):
        source = await add_source(pool, token=f"c{h}", company=f"C{h}")
        reqs += [{"source_id": source, "host_key": f"c{h}", "purpose": "feed",
                  "url": f"{server.base}/b/{h}/{p}"} for p in range(PAGES)]
    total = HOSTS * PAGES
    assert await enqueue(pool, run_id, reqs) == total

    await kill_when_done(pool, total // 4)
    after_first = await pool.fetchval("SELECT count(*) FROM requests WHERE status='done'")
    leased = await pool.fetchval("SELECT count(*) FROM requests WHERE status='leased'")
    assert 0 < after_first < total and leased > 0  # it really died in the middle of the work
    await kill_when_done(pool, total // 2)
    proc = await start_fetch()
    async with asyncio.timeout(90):
        assert await proc.wait() == 0
    await server.stop()

    assert await pool.fetchval("SELECT count(*) FROM requests WHERE status='done'") == total
    # Exactly one capture per request, all of them parsed.
    assert await pool.fetchval("SELECT count(*) FROM captures") == total
    assert await pool.fetchval("SELECT count(DISTINCT request_id) FROM captures") == total
    assert await pool.fetchval("SELECT count(*) FROM captures WHERE parse_status<>'ok'") == 0
    # Exactly the published jobs, each once, each with one snapshot.
    expected = {str(j) for h in range(1, HOSTS + 1) for p in range(PAGES) for j in job_ids(h, p, JOBS)}
    got = [r[0] for r in await pool.fetch("SELECT external_id FROM jobs")]
    assert len(got) == len(expected) and set(got) == expected
    assert await pool.fetchval("SELECT count(*) FROM job_snapshots") == len(expected)
    # Finished work was not fetched again after a restart: only requests in flight at a kill
    # (at most one per host and kill) and the injected 500s were asked for twice.
    boards = {p: n for p, n in server.hits.items() if p.startswith("/b/")}
    assert len(boards) == total
    ok_attempts = await pool.fetchval("SELECT count(*) FROM request_attempts WHERE error IS NULL")
    assert ok_attempts == total
    logged = await pool.fetchval("SELECT count(*) FROM request_attempts")
    assert sum(boards.values()) - logged <= 2 * HOSTS
