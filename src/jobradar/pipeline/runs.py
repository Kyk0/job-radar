"""Runs: start or resume, enqueue live requests, close jobs that are gone, finish."""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any

import asyncpg

from ..crawler.engine import enqueue
from ..parsers.registry import PLATFORMS

log = logging.getLogger("jobradar.runs")

# A listing that shrinks this much is more often a broken page than a hiring freeze.
DROP_MIN_JOBS = 20
DROP_RATIO = 0.2


async def get_run(pool: asyncpg.Pool, kind: str, run_key: str) -> int:
    """The same key always gives the same run, which is what makes a restart a resume."""
    return int(await pool.fetchval(
        "INSERT INTO runs(kind, run_key) VALUES ($1,$2) "
        "ON CONFLICT (run_key) DO UPDATE SET run_key=EXCLUDED.run_key RETURNING id",
        kind, run_key))


def today_key() -> str:
    return f"live:{datetime.now(UTC).date().isoformat()}"


async def enqueue_live(pool: asyncpg.Pool, run_id: int, limit: int | None = None,
                       kinds: list[str] | None = None) -> int:
    rows = await pool.fetch(
        # Known and new boards take turns, the longest unread first. On a host too slow for one day
        # (Workable) both groups move on; all other hosts are read completely anyway.
        "SELECT id, kind, token, host_key, config, needs_js FROM sources "
        "WHERE status IN ('active','candidate') AND ($2::text[] IS NULL OR kind = ANY($2)) "
        "ORDER BY row_number() OVER (PARTITION BY kind, status ORDER BY last_ok_at NULLS FIRST, id), "
        "status, id LIMIT $1", limit, kinds)
    reqs: list[dict[str, Any]] = []
    for s in rows:
        platform = PLATFORMS.get(s["kind"])
        if platform:
            reqs.append({"source_id": s["id"], "host_key": s["host_key"],
                         "url": platform.url(s["token"]), "purpose": "feed"})
        else:
            meta = s["config"].get("meta", {}) | ({"js": True} if s["needs_js"] else {})
            for url in s["config"].get("start_urls") or [s["token"]]:
                reqs.append({"source_id": s["id"], "host_key": s["host_key"], "url": url,
                             "purpose": "listing", "meta": meta})
    return await enqueue(pool, run_id, reqs)


async def finalize_sources(pool: asyncpg.Pool, run_id: int) -> dict[str, int]:
    """After fetch and parse: per source, decide if we saw the whole listing. Only then may a
    missing job be marked as closed. Safe to repeat."""
    async with pool.acquire() as c, c.transaction():
        await c.execute(
            """
            CREATE TEMP TABLE fin ON COMMIT DROP AS
            WITH req AS (
              SELECT source_id, count(*) FILTER (WHERE status IN ('pending','leased')) AS open_reqs,
                     count(*) FILTER (WHERE status IN ('failed','skipped')) AS bad,
                     bool_or(http_status IN (404,410)) AS gone,
                     bool_or(status='skipped' AND error='robots.txt') AS robots,
                     bool_or(status='skipped' AND error='time budget') AS no_time,
                     bool_or(http_status IN (401,403,451)) AS blocked
              FROM requests WHERE run_id=$1 AND purpose<>'detail'
                -- A source we switched off (a mirror board) must not come back to life here.
                AND source_id NOT IN (SELECT id FROM sources WHERE status='disabled')
              GROUP BY 1),
            -- A detail page that failed hides one job. 404 is an answer: that job is gone.
            det AS (
              SELECT q.source_id, count(*) FILTER (WHERE q.status IN ('pending','leased','skipped')
                  OR (q.status='failed' AND coalesce(q.http_status,0) NOT IN (404,410))
                  OR k.parse_status IN ('error','pending')) AS bad_detail
              FROM requests q LEFT JOIN captures k ON k.request_id=q.id
              WHERE q.run_id=$1 AND q.purpose='detail' GROUP BY 1),
            cap AS (
              SELECT source_id, count(*) AS n, max(captured_at) AS captured_at,
                     min(captured_at) AS first_captured_at,
                     count(*) FILTER (WHERE parse_status IN ('error','pending')) AS bad_parse,
                     bool_and(coalesce((meta->>'complete')::boolean, false)) AS complete
              FROM captures WHERE run_id=$1 AND origin='live' AND page_type<>'detail' GROUP BY 1),
            -- One pass over the snapshots. A subquery per source took hours with 330,000 jobs.
            cnt AS (
              SELECT k.source_id, count(*) AS jobs FROM job_snapshots js
              JOIN captures k ON k.id=js.capture_id WHERE k.run_id=$1 GROUP BY 1)
            SELECT req.*, cap.n, cap.captured_at, cap.first_captured_at, cap.bad_parse,
              cap.complete, coalesce(det.bad_detail, 0) AS bad_detail,
              coalesce(cnt.jobs, 0) AS jobs,
              -- The larger of the last two days: a sudden small list must hold for three days in a
              -- row before it is believed and closes jobs.
              (SELECT max(p.job_count) FROM (SELECT job_count FROM source_snapshots
                WHERE source_id=req.source_id AND origin='live' AND run_id<>$1
                ORDER BY snapshot_date DESC LIMIT 2) p) AS prev
            FROM req LEFT JOIN cap USING (source_id) LEFT JOIN det USING (source_id)
            LEFT JOIN cnt USING (source_id)
            """, run_id)
        await c.execute(
            """
            INSERT INTO source_snapshots(source_id, snapshot_date, origin, captured_at, job_count,
                                         complete, run_id)
            SELECT source_id, (captured_at AT TIME ZONE 'UTC')::date, 'live', captured_at, jobs,
                   complete AND open_reqs=0 AND bad=0 AND bad_parse=0 AND bad_detail=0
                   AND NOT (coalesce(prev,0) >= $2 AND jobs < prev * $3::float8), $1
            FROM fin WHERE n > 0 AND bad_parse < n
            ON CONFLICT (source_id, snapshot_date, origin) DO UPDATE SET
              captured_at=EXCLUDED.captured_at, job_count=EXCLUDED.job_count,
              complete=EXCLUDED.complete, run_id=EXCLUDED.run_id
            WHERE EXCLUDED.captured_at >= source_snapshots.captured_at
            """, run_id, DROP_MIN_JOBS, DROP_RATIO)
        closed = await c.execute(
            """
            UPDATE jobs j SET is_open=false, closed_at=ss.captured_at
            FROM source_snapshots ss JOIN fin USING (source_id)
            WHERE ss.run_id=$1 AND ss.origin='live' AND ss.complete AND j.source_id=ss.source_id
              AND ss.captured_at=fin.captured_at
              AND j.is_open AND j.last_seen_at < fin.first_captured_at
            """, run_id)
        # Source health: works -> active; 404 -> dead at once for a candidate, after 3 days for an
        # active one; robots.txt or a block -> dropped.
        await c.execute(
            "UPDATE sources s SET status='active', status_reason=NULL, consecutive_failures=0, "
            "last_ok_at=fin.captured_at FROM fin WHERE s.id=fin.source_id AND fin.n>0 "
            "AND fin.bad_parse=0 AND s.last_ok_at IS DISTINCT FROM fin.captured_at")
        await c.execute(
            """
            UPDATE sources s SET consecutive_failures = CASE WHEN r.finished_at IS NULL
                THEN s.consecutive_failures+1 ELSE s.consecutive_failures END,
              status = CASE WHEN robots OR blocked THEN 'blocked'
                WHEN (gone OR bad_parse>0) AND s.status='candidate' THEN 'dead'
                WHEN gone AND s.consecutive_failures>=2 THEN 'dead'
                WHEN s.consecutive_failures>=6 THEN 'dead' ELSE s.status END,
              status_reason = CASE WHEN robots THEN 'robots.txt' WHEN blocked THEN 'http block'
                WHEN gone THEN 'http 404' WHEN bad_parse>0 THEN 'parse error' ELSE 'failed' END
            FROM fin, runs r WHERE r.id=$1 AND s.id=fin.source_id AND open_reqs=0 AND NOT no_time
              AND (coalesce(fin.n,0)=0 OR fin.bad_parse>0)
            """, run_id)
        # Nobody can apply on a board that is gone. A board that blocks us or was dropped is not read any
        # more, so its jobs are not known to be open; closed_at stays empty, because we did not see it.
        gone = await c.execute(
            "UPDATE jobs j SET is_open=false, closed_at=CASE WHEN s.status_reason='http 404' THEN now() END "
            "FROM sources s WHERE s.id=j.source_id AND j.is_open AND s.status IN ('dead','blocked','disabled')")
    return {"closed": int(closed.split()[-1]), "closed_with_board": int(gone.split()[-1])}


async def skip_rest(pool: asyncpg.Pool, run_id: int) -> int:
    """The time budget is over: what was not fetched waits for the next run, and is counted."""
    tag = await pool.execute(
        "UPDATE requests SET status='skipped', error='time budget', finished_at=now(), "
        "lease_until=NULL WHERE run_id=$1 AND status IN ('pending','leased')", run_id)
    return int(tag.split()[-1])


async def finish_run(pool: asyncpg.Pool, run_id: int, extra: dict[str, Any] | None = None) -> dict[str, Any]:
    row = await pool.fetchrow(
        """
        SELECT count(*) AS requests, count(*) FILTER (WHERE status='done') AS done,
               count(*) FILTER (WHERE status='failed') AS failed,
               count(*) FILTER (WHERE status='failed' AND http_status IN (404,410)) AS not_found,
               count(*) FILTER (WHERE status='skipped') AS skipped,
               count(*) FILTER (WHERE status IN ('pending','leased')) AS left
        FROM requests WHERE run_id=$1
        """, run_id)
    stats = dict(row) | (extra or {})
    await pool.execute(
        "UPDATE runs SET stats=stats||$2, finished_at=CASE WHEN finished_at IS NULL OR EXISTS "
        # A finished run can get more work (a wider source list); then it ends when that ends.
        "(SELECT 1 FROM requests q WHERE q.run_id=runs.id AND q.finished_at > runs.finished_at) "
        "THEN now() ELSE finished_at END, "
        "status=CASE WHEN $3 THEN 'done' ELSE 'failed' END WHERE id=$1",
        run_id, stats, row["left"] == 0)
    return stats
