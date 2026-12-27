"""Parse saved captures into jobs and snapshots. Never makes a request.

CPU work (parsing, text cleaning) runs in a process pool; the parent process writes to the
database. One capture = one transaction, and every write is an upsert, so running this twice or
after a crash gives the same tables.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import multiprocessing
import os
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from datetime import datetime
from typing import Any

import asyncpg

from .. import rawstore
from ..parsers.base import ParseContext, ParseError
from ..parsers.jsonld import same_site, site_country
from ..parsers.registry import get_parser
from .normalize import to_row

log = logging.getLogger("jobradar.parse")

PARSE_BATCH = 500
MAX_STORE_TRIES = 3


def parse_capture(
    parser: str, sha: str, url: str, page_type: str, token: str, captured_at: datetime,
    meta: dict[str, Any],
) -> dict[str, Any]:
    """Runs in a worker process. Any exception of a parser becomes a stored error."""
    try:
        fn, version = get_parser(parser)
        body = rawstore.load(sha)
        result = fn(body, ParseContext(url, page_type, token, captured_at, meta))
        rows: dict[str, dict[str, Any]] = {}
        dropped = 0
        own_site = parser == "jsonld" or parser.startswith("site:")
        if own_site:
            # A company page may link its adverts on a job board. We never follow them there.
            result.next_urls = [n for n in result.next_urls if same_site(n[0], url)]
            result.jobs = [j for j in result.jobs if same_site(j.url, url)]
        for job in result.jobs:
            row = to_row(job, captured_at)
            if row and own_site and row["country"] is None:
                row["country"] = site_country(url)
            if row is None:
                dropped += 1
            else:
                rows[row["external_id"]] = row
        return {
            "status": "ok" if rows else "empty", "version": version,
            "rows": json.dumps(list(rows.values())), "n": len(rows), "dropped": dropped,
            "complete": result.complete and not meta.get("partial"), "next": result.next_urls,
            "company": result.company_name, "expected": result.expected_count, "error": None,
        }
    except ParseError as e:
        return {"status": "error", "error": f"ParseError: {e}"[:500], "version": None}
    except Exception as e:  # noqa: BLE001 - a broken site must not stop the others
        return {"status": "error", "error": f"{type(e).__name__}: {e}"[:500], "version": None}


COLUMNS = (
    "external_id text, requisition_id text, url text, title text, title_norm text, "
    "location_raw text, location_norm text, country text, remote boolean, workplace text, "
    "level text, department text, employment_type text, salary_min numeric, salary_max numeric, "
    "salary_currency text, salary_period text, skills text[], description text, desc_hash text, "
    "simhash bigint, published_at timestamptz, source_updated_at timestamptz"
)
NAMES = [c.strip().split(" ")[0] for c in COLUMNS.split(",")]
# Fields that an archive listing often lacks: keep the known value instead of erasing it.
_KEEP = {"requisition_id", "location_raw", "country", "remote", "workplace", "level", "department",
         "employment_type", "description", "desc_hash", "simhash", "published_at",
         "source_updated_at"}


def _set_clause() -> str:
    parts = []
    for n in NAMES[1:]:
        new = f"EXCLUDED.{n}"
        if n in _KEEP:
            new = f"coalesce(EXCLUDED.{n}, jobs.{n})"
        elif n == "location_norm":
            new = "coalesce(nullif(EXCLUDED.location_norm,''), jobs.location_norm)"
        elif n == "skills":
            new = "CASE WHEN EXCLUDED.description IS NULL THEN jobs.skills ELSE EXCLUDED.skills END"
        # An older capture fills gaps but never overwrites what a newer one said.
        # '' and '{}' are the empty values of the two NOT NULL columns.
        old = {"location_norm": "nullif(jobs.location_norm, '')",
               "skills": "nullif(jobs.skills, '{}')"}.get(n, f"jobs.{n}")
        parts.append(
            f"{n} = CASE WHEN EXCLUDED.last_seen_at >= jobs.last_seen_at THEN {new} "
            f"ELSE coalesce({old}, EXCLUDED.{n}) END"
        )
    return ", ".join(parts)


UPSERT_JOBS = f"""
WITH r AS (SELECT * FROM jsonb_to_recordset($1::text::jsonb) AS t({COLUMNS})),
up AS (
  INSERT INTO jobs (source_id, {", ".join(NAMES)}, first_seen_at, last_seen_at, seen_live, is_open)
  SELECT $2, {", ".join("coalesce(r.skills,'{}')" if n == "skills" else "r." + n for n in NAMES)},
         $3, $3, $4, $4 FROM r
  ON CONFLICT (source_id, external_id) DO UPDATE SET {_set_clause()},
    first_seen_at = least(jobs.first_seen_at, EXCLUDED.first_seen_at),
    last_seen_at = greatest(jobs.last_seen_at, EXCLUDED.last_seen_at),
    seen_live = jobs.seen_live OR EXCLUDED.seen_live,
    is_open = CASE WHEN EXCLUDED.is_open AND EXCLUDED.last_seen_at >= jobs.last_seen_at
              THEN true ELSE jobs.is_open END,
    closed_at = CASE WHEN EXCLUDED.is_open AND EXCLUDED.last_seen_at >= jobs.last_seen_at
              THEN NULL ELSE jobs.closed_at END
  RETURNING id, external_id
)
INSERT INTO job_snapshots(job_id, snapshot_date, origin, captured_at, capture_id, title,
                          location_raw, desc_hash, source_updated_at)
SELECT up.id, ($3 AT TIME ZONE 'UTC')::date, $5, $3, $6, r.title, r.location_raw, r.desc_hash,
       r.source_updated_at
FROM up JOIN r USING (external_id)
-- The latest capture of a day wins. Two runs can meet on one UTC day (one passes midnight), and
-- each needs to find the jobs it saw.
ON CONFLICT (job_id, snapshot_date, origin) DO UPDATE SET captured_at=EXCLUDED.captured_at,
  capture_id=EXCLUDED.capture_id, title=EXCLUDED.title, location_raw=EXCLUDED.location_raw,
  desc_hash=EXCLUDED.desc_hash, source_updated_at=EXCLUDED.source_updated_at
WHERE EXCLUDED.captured_at >= job_snapshots.captured_at
"""


async def store_result(pool: asyncpg.Pool, cap: asyncpg.Record, res: dict[str, Any]) -> None:
    async with pool.acquire() as c, c.transaction():
        if res["status"] in ("ok", "empty"):
            # Jobs of one source are written by one transaction at a time (pages may overlap).
            await c.execute("SELECT pg_advisory_xact_lock(1, $1::int)", cap["source_id"] % 2**31)
            if res["n"]:
                await c.execute(UPSERT_JOBS, res["rows"], cap["source_id"], cap["captured_at"],
                                cap["origin"] == "live", cap["origin"], cap["id"])
            if res["company"]:
                name = str(res["company"]).strip()[:200]
                await c.execute(
                    "UPDATE companies c SET name=$2, name_norm=$3 FROM sources s "
                    "WHERE s.id=$1 AND c.id=s.company_id AND c.name=s.token AND $2<>''",
                    cap["source_id"], name, norm(name))
        meta = dict(cap["meta"])
        meta.update({k: res.get(k) for k in ("complete", "expected", "dropped")
                     if res.get(k) is not None})
        await c.execute(
            "UPDATE captures SET parse_status=$2, parse_error=$3, parser_version=$4, "
            "jobs_found=$5, parsed_at=now(), meta=$6 WHERE id=$1",
            cap["id"], res["status"], res.get("error"), res.get("version"), res.get("n"), meta)
        # Pagination and job pages join the same run and the same queue. A job page is fetched only
        # while its job has no description, so a daily run stays small on sites with many jobs.
        for url, page_type in (res.get("next") or []) if cap["run_id"] else []:
            await c.execute(
                "INSERT INTO requests(run_id, source_id, host_key, url, purpose, meta) "
                "SELECT $1, s.id, s.host_key, $3, $4::text, coalesce(s.config->'meta', '{}') || "
                "  CASE WHEN s.needs_js THEN '{\"js\": true}'::jsonb ELSE '{}' END "
                "FROM sources s WHERE s.id=$2 AND NOT ($4::text='detail' AND EXISTS ("
                "  SELECT 1 FROM jobs j WHERE j.source_id=s.id AND j.url=$3 "
                "  AND j.description IS NOT NULL)) ON CONFLICT DO NOTHING",
                cap["run_id"], cap["source_id"], url, page_type)


def norm(name: str) -> str:
    from ..text import norm_company

    return norm_company(name)


async def parse_pending(
    pool: asyncpg.Pool, run_id: int | None = None, workers: int | None = None,
    stop: asyncio.Event | None = None,
) -> dict[str, int]:
    """Parse everything that waits. With `stop`, keep polling until it is set (streaming mode)."""
    workers = workers or min(20, (os.cpu_count() or 4) // 3)
    totals = {"ok": 0, "empty": 0, "error": 0, "jobs": 0}
    loop = asyncio.get_running_loop()
    sem = asyncio.Semaphore(workers * 2)
    running: set[asyncio.Task[None]] = set()
    finished = asyncio.Event()
    failures: Counter[int] = Counter()
    broken: list[BaseException] = []

    async def one(ex: ProcessPoolExecutor, cap: asyncpg.Record) -> None:
        async with sem:
            res = await loop.run_in_executor(
                ex, parse_capture, cap["parser"], cap["sha256"], cap["url"], cap["page_type"],
                cap["token"], cap["captured_at"], cap["meta"])
            try:
                await store_result(pool, cap, res)
            except asyncpg.PostgresError as e:
                # A deadlock or a restart passes, so the capture stays pending and is read again.
                # Data the database refuses every time must not keep this loop busy forever.
                failures[cap["id"]] += 1
                if failures[cap["id"]] < MAX_STORE_TRIES:
                    raise
                res = {"status": "error", "error": f"store: {type(e).__name__}: {e}"[:500]}
                await store_result(pool, cap, res)
            totals[res["status"]] += 1
            totals["jobs"] += res.get("n") or 0

    def done(task: asyncio.Task[None]) -> None:
        running.discard(task)
        finished.set()
        if not task.cancelled() and (e := task.exception()):
            log.error("parse task failed", exc_info=e)
            if isinstance(e, BrokenProcessPool):
                broken.append(e)

    async def wait_until(limit: int, seconds: float | None = None) -> None:
        """Until at most `limit` tasks run, or the time is over. One wake-up costs the same with
        five running tasks or five hundred, which asyncio.wait() on all of them does not."""
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(seconds):
                while len(running) > limit:
                    finished.clear()
                    await finished.wait()

    # Not "fork": a forked worker keeps a copy of every open pipe of the crawler. The browser's helper
    # process then never sees its input close, and the crawler waits for it forever at the end.
    with ProcessPoolExecutor(workers, mp_context=multiprocessing.get_context("forkserver")) as ex:
        last_id = 0
        while True:
            if broken:  # a worker was killed; the pool cannot recover, a restart of the step can
                raise broken[0]
            stopping = stop is None or stop.is_set()
            caps = await pool.fetch(
                "SELECT c.*, s.token, coalesce(c.meta->>'parser', s.parser) AS parser "
                "FROM captures c JOIN sources s ON s.id=c.source_id "
                "WHERE c.parse_status='pending' AND ($1::bigint IS NULL OR c.run_id=$1) "
                "AND c.id > $2 ORDER BY c.id LIMIT $3", run_id, last_id, PARSE_BATCH)
            for cap in caps:
                task = asyncio.create_task(one(ex, cap))
                running.add(task)
                task.add_done_callback(done)
                last_id = cap["id"]
            if len(caps) == PARSE_BATCH:
                await wait_until(PARSE_BATCH // 2)
            elif running:
                await wait_until(0, 1)
            elif not caps:
                # Ids can commit out of order, so look at the full range once more before leaving.
                if stopping and last_id == 0:
                    return totals
                last_id = 0
                if not stopping:
                    await asyncio.sleep(1)
