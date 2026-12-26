"""Load test on a LOCAL mock server: `python -m jobradar.loadtest --pages 100000`.

Never point this at a real site. It starts jobradar.mockserver on 127.0.0.1, crawls it with the
real Crawler and the real parse step, and compares every table with what the mock published.
It uses its own database (jobradar_loadtest) and raw directory (var/loadtest) and removes both.

The crawl and parse stages run in child processes with changed settings, so this can never write
to the real database, and the peak memory of each stage is measured on its own.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import platform
import resource
import shutil
import subprocess
import sys
import time
from dataclasses import asdict, replace
from datetime import UTC, datetime
from typing import Any

import asyncpg

from . import db, rawstore
from .config import ROOT, settings
from .crawler.engine import Crawler, enqueue
from .mockserver import MockConfig, job_ids
from .pipeline import runs
from .pipeline.parse import parse_pending

DB_NAME = "jobradar_loadtest"
VAR_DIR = ROOT / "var" / "loadtest"
RUN_KEY = "live:loadtest"
PAGES_PER_COMPANY = 200
DB_CONNECTIONS = 16  # the live crawl uses the same PostgreSQL server; leave it enough connections
FAULTS = MockConfig(latency=0.02, slow=2.0, retry_after=1, rate_429=0.01, rate_500=0.02,
                    rate_slow=0.005, rate_broken=0.005)


def peak_mb(who: int) -> float:
    return round(resource.getrusage(who).ru_maxrss / 1024, 1)


async def stage_crawl(base: str, pages: int, connections: int) -> dict[str, Any]:
    pool = await db.create_pool(DB_CONNECTIONS)
    run_id = await runs.get_run(pool, "live", RUN_KEY)
    companies = -(-pages // PAGES_PER_COMPANY)
    await pool.execute(
        "INSERT INTO companies(name, name_norm, origin) SELECT 'Mock ' || n, 'mock ' || n, 'loadtest' "
        "FROM generate_series(1, $1::int) n", companies)
    await pool.execute(
        "INSERT INTO sources(company_id, kind, token, host_key, parser, discovered_via) "
        "SELECT id, 'greenhouse', 'mock' || id, 'mock' || id, 'greenhouse', 'loadtest' FROM companies")
    await enqueue(pool, run_id, [
        {"source_id": n // PAGES_PER_COMPANY + 1, "host_key": f"mock{n // PAGES_PER_COMPANY + 1}",
         "url": f"{base}/b/{n // PAGES_PER_COMPANY + 1}/{n % PAGES_PER_COMPANY}", "purpose": "feed"}
        for n in range(pages)])
    started = time.monotonic()
    # The per-host interval is off: it is a courtesy to real sites and would only measure itself.
    await Crawler(pool, run_id, max_connections=connections, default_interval=0,
                  check_robots=False).run()
    seconds = time.monotonic() - started
    await pool.close()
    return {"seconds": round(seconds, 1), "pages_per_s": round(pages / seconds, 1),
            "peak_rss_mb": peak_mb(resource.RUSAGE_SELF)}


async def stage_parse(workers: int) -> dict[str, Any]:
    pool = await db.create_pool(DB_CONNECTIONS)
    started = time.monotonic()
    totals = await parse_pending(pool, workers=workers)
    seconds = time.monotonic() - started
    await pool.close()
    return {**totals, "seconds": round(seconds, 1), "jobs_per_s": round(totals["jobs"] / seconds, 1),
            "workers": workers, "peak_rss_mb_parent": peak_mb(resource.RUSAGE_SELF),
            "peak_rss_mb_largest_worker": peak_mb(resource.RUSAGE_CHILDREN)}


RESULT_SQL = """
SELECT (SELECT count(*) FROM requests) AS requests,
  (SELECT count(*) FROM requests WHERE status='done') AS requests_done,
  (SELECT count(*) FROM requests WHERE status='failed') AS requests_failed,
  (SELECT count(*) FROM request_attempts) AS attempts,
  (SELECT count(*) FROM request_attempts WHERE error IS NOT NULL) AS attempts_failed,
  (SELECT count(*) FROM captures) AS captures,
  (SELECT count(*) FROM captures WHERE parse_status='ok') AS captures_parsed,
  (SELECT count(*) FROM jobs) AS jobs,
  (SELECT count(DISTINCT (source_id, external_id)) FROM jobs) AS distinct_jobs,
  (SELECT count(*) FROM job_snapshots) AS job_snapshots,
  (SELECT count(*) FROM (SELECT external_id::bigint AS x FROM jobs
     EXCEPT SELECT unnest($1::bigint[])) d) AS unexpected_jobs,
  (SELECT count(*) FROM (SELECT unnest($1::bigint[])
     EXCEPT SELECT external_id::bigint FROM jobs) d) AS lost_jobs
"""
LATENCY_SQL = """
SELECT coalesce(http_status::text, 'no answer') || CASE WHEN error IS NULL THEN ''
         WHEN http_status=200 THEN ' (broken body)' ELSE '' END AS answer, count(*) AS n,
       percentile_cont(0.5) WITHIN GROUP (ORDER BY elapsed_ms) AS p50_ms,
       percentile_cont(0.95) WITHIN GROUP (ORDER BY elapsed_ms) AS p95_ms,
       percentile_cont(0.99) WITHIN GROUP (ORDER BY elapsed_ms) AS p99_ms
FROM request_attempts GROUP BY ROLLUP (1) ORDER BY 2 DESC
"""


async def measure(pages: int) -> dict[str, Any]:
    expected = [j for n in range(pages) for j in job_ids(
        n // PAGES_PER_COMPANY + 1, n % PAGES_PER_COMPANY, FAULTS.jobs_per_page)]
    conn: Any = await db.connect(replace(settings, pg_db=DB_NAME).dsn)
    out: dict[str, Any] = dict(await conn.fetchrow(RESULT_SQL, expected))
    out["jobs_expected"] = len(expected)
    out["database_mb"] = round(await conn.fetchval("SELECT pg_database_size($1)", DB_NAME) / 1e6)
    out["latency"] = [{**dict(r), "answer": r["answer"] or "all"}
                      for r in await conn.fetch(LATENCY_SQL)]
    await conn.close()
    return out


async def admin(statement: str) -> None:
    conn: Any = await asyncpg.connect(replace(settings, pg_db="postgres").dsn)
    try:
        await conn.execute(statement)
    finally:
        await conn.close()


async def cleanup() -> None:
    await admin(f"DROP DATABASE IF EXISTS {DB_NAME} WITH (FORCE)")
    shutil.rmtree(VAR_DIR, ignore_errors=True)


def child(*args: str) -> dict[str, Any]:
    env = {**os.environ, "JR_PG_DB": DB_NAME, "JR_VAR": str(VAR_DIR)}
    out = subprocess.run([sys.executable, "-m", "jobradar.loadtest", *args], env=env, check=True,
                         stdout=subprocess.PIPE, text=True).stdout
    return dict(json.loads(out.splitlines()[-1]))


def orchestrate(pages: int, connections: int, workers: int) -> dict[str, Any]:
    asyncio.run(cleanup())
    asyncio.run(admin(f"CREATE DATABASE {DB_NAME}"))
    asyncio.run(db.migrate(replace(settings, pg_db=DB_NAME).dsn))
    (VAR_DIR / "raw").mkdir(parents=True)
    options = [x for k, v in asdict(FAULTS).items() for x in ("--" + k.replace("_", "-"), str(v))]
    server = subprocess.Popen([sys.executable, "-m", "jobradar.mockserver", *options],
                              stdout=subprocess.PIPE, text=True)
    try:
        assert server.stdout is not None
        base = f"http://127.0.0.1:{int(server.stdout.readline())}"
        report: dict[str, Any] = {
            "what": "LOCAL MOCK SERVER on 127.0.0.1, not real sites",
            "measured_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "machine": {"cpus": os.cpu_count(), "load_before": os.getloadavg()[0],
                        "python": platform.python_version()},
            "pages": pages, "connections": connections, "mock": asdict(FAULTS)}
        report["crawl"] = child("--stage", "crawl", "--base", base, "--pages", str(pages),
                                "--connections", str(connections))
        raw = [p.stat() for p in (VAR_DIR / "raw").rglob("*.zst")]
        report["raw_files"] = {"count": len(raw), "mb": round(sum(s.st_size for s in raw) / 1e6, 1)}
        report["parse"] = child("--stage", "parse", "--workers", str(workers))
        report["result"] = asyncio.run(measure(pages))
    finally:
        server.terminate()
        asyncio.run(cleanup())
    return report


def markdown(r: dict[str, Any]) -> str:
    c, p, x, m = r["crawl"], r["parse"], r["result"], r["mock"]
    latency = "\n".join(f"| {a['answer']} | {a['n']} | {a['p50_ms']:.0f} | {a['p95_ms']:.0f} | "
                        f"{a['p99_ms']:.0f} |" for a in x["latency"])
    return f"""# Load test on a local mock server

**These numbers come from made-up pages served on 127.0.0.1. They are not real jobs or sites.**
They show what the crawler and the database can do; a real run is limited by the polite
interval between requests to one host (1 second by default). Written by `python -m jobradar.loadtest --pages {r["pages"]}` at {r["measured_at"]};
raw numbers in `loadtest.json`. The test database and raw files are deleted after the test.

Faults on the first answer of a URL: {m["rate_429"]:.1%} 429 with Retry-After {m["retry_after"]} s,
{m["rate_500"]:.1%} 500, {m["rate_slow"]:.1%} slow ({m["slow"]} s), {m["rate_broken"]:.1%} broken off in the
middle. Every other answer waits {m["latency"] * 1000:.0f} ms. {r["connections"]} connections.
The machine is shared; its load at the start was {r["machine"]["load_before"]:.1f} on
{r["machine"]["cpus"]} CPUs.

| | |
|---|---|
| Pages requested | {x["requests"]} |
| Pages fetched in the end | {x["requests_done"]} ({x["requests_done"] / x["requests"]:.3%}) |
| HTTP attempts, of them failed | {x["attempts"]}, {x["attempts_failed"]} |
| Crawl time | {c["seconds"]} s, {c["pages_per_s"]} pages/s |
| Peak memory of the crawler | {c["peak_rss_mb"]} MB |
| Parse time | {p["seconds"]} s, {p["jobs_per_s"]} jobs/s with {p["workers"]} workers |
| Peak memory of the parser | {p["peak_rss_mb_parent"]} MB |
| Peak memory of the largest parse worker | {p["peak_rss_mb_largest_worker"]} MB |
| Jobs published by the mock / in the database | {x["jobs_expected"]} / {x["jobs"]} |
| Lost / unexpected jobs | {x["lost_jobs"]} / {x["unexpected_jobs"]} |
| Captures / job snapshots | {x["captures"]} / {x["job_snapshots"]} |

Response time per attempt, seen by the crawler (includes waiting in the client):

| Answer | Attempts | p50 ms | p95 ms | p99 ms |
|---|---|---|---|---|
{latency}
"""


def main() -> None:
    a = argparse.ArgumentParser(description=__doc__)
    a.add_argument("--pages", type=int, default=100_000)
    a.add_argument("--connections", type=int, default=200)
    a.add_argument("--workers", type=int, default=16)
    a.add_argument("--stage", choices=["crawl", "parse"])
    a.add_argument("--base")
    a.add_argument("--no-report", action="store_true", help="print the result, write no files")
    o = a.parse_args()
    if o.stage:
        # Only the orchestrator starts a stage, with the settings of the test database.
        if settings.pg_db != DB_NAME or rawstore.RAW.parent != VAR_DIR:
            raise SystemExit("refusing to run a load test stage outside its own database")
        if o.stage == "crawl" and not (o.base or "").startswith("http://127.0.0.1:"):
            raise SystemExit("the load test only talks to 127.0.0.1")
        stage = stage_crawl(o.base, o.pages, o.connections) if o.stage == "crawl" else stage_parse(
            o.workers)
        print(json.dumps(asyncio.run(stage)))
        return
    report = orchestrate(o.pages, o.connections, o.workers)
    print(json.dumps(report, indent=1))
    if not o.no_report:
        (ROOT / "reports" / "loadtest.json").write_text(json.dumps(report, indent=1) + "\n")
        (ROOT / "reports" / "loadtest.md").write_text(markdown(report))


if __name__ == "__main__":
    main()
