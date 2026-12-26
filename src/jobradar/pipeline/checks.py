"""Data checks after a run: `python -m jobradar.pipeline.checks --run-key live:2026-12-25`.

Every finding is a row in quality_issues: one per run, check and source, or with source_id NULL for
the whole run. Running it again replaces the findings of these checks for that run.

Severity: info    = worth knowing, normal for some sites (a board that shows no publish date)
          warning = look at this source or field
          error   = the run as a whole cannot be trusted. Only this gives exit code 1
One broken source is always a warning: with thousands of sites some are broken every day.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from typing import Any, NamedTuple

import asyncpg

from .. import db
from ..text import EMAIL, PHONE, PHONE_LABEL
from .dedupe import company_groups

log = logging.getLogger("jobradar.checks")

FAILED_SOURCES_ERROR = 0.20   # share of known sources without a usable answer
PARSE_ERROR_ERROR = 0.20      # share of responses the parsers could not read
MISSING_SHARE = 0.5           # a source is reported when this share of its jobs lacks a field
MISSING_MIN_JOBS = 10
DROP_MIN_JOBS = 10
DROP_SHARE = 0.5
MIRROR_SHARE = 0.8


class Issue(NamedTuple):
    source_id: int | None
    check: str
    severity: str
    affected: int
    detail: dict[str, Any]


# Open jobs of the sources that this run fetched.
SCOPE = ("jobs j JOIN sources s ON s.id=j.source_id WHERE j.is_open AND s.id IN "
         "(SELECT source_id FROM captures WHERE run_id=$1)")

MISSING = {
    "missing_description": "j.description IS NULL",
    "missing_location": "j.location_raw IS NULL",
    "missing_published_at": "j.published_at IS NULL",
    "missing_country": "j.country IS NULL",
}

# Rough size of one unit in US dollars. Only the order of magnitude matters here: the check looks
# for a pay that is wrong by a factor of ten or more, never converts a pay for display.
_USD = ("(VALUES ('USD',1.0),('EUR',1.1),('GBP',1.3),('CHF',1.1),('CAD',0.7),('AUD',0.65),"
        "('NZD',0.6),('SGD',0.75),('PLN',0.25),('SEK',0.1),('NOK',0.1),('DKK',0.15),('CZK',0.045),"
        "('RON',0.22),('HUF',0.0028),('INR',0.012),('PHP',0.017),('MXN',0.055),('BRL',0.19),"
        "('CNY',0.14),('HKD',0.13),('JPY',0.0067),('ILS',0.28),('ZAR',0.055),('AED',0.27),"
        "('MYR',0.22),('COP',0.00025)) AS fx(code, usd)")
_YEAR = ("CASE WHEN j.salary_period ~* 'hour' THEN 2080 WHEN j.salary_period ~* 'day' THEN 260 "
         "WHEN j.salary_period ~* 'bi-?week|two weeks' THEN 26 WHEN j.salary_period ~* 'week' THEN 52 "
         "WHEN j.salary_period ~* 'month' THEN 12 WHEN j.salary_period ~* 'year' THEN 1 END")
_PAY = (f"(SELECT coalesce(j.salary_max, j.salary_min) * fx.usd * {_YEAR} FROM {_USD} "
        "WHERE fx.code=j.salary_currency)")

# check -> (severity, condition on a job)
INVALID = {
    "published_in_future": ("warning", "j.published_at > now() + interval '1 day'"),
    "published_before_2000": ("warning", "j.published_at < '2000-01-01'"),
    "published_over_2_years_ago": ("info", "j.published_at BETWEEN '2000-01-01' "
                                           "AND now() - interval '2 years'"),
    "salary_min_above_max": ("warning", "j.salary_min > j.salary_max"),
    "salary_absurd": ("warning", f"({_PAY} < 1000 OR {_PAY} > 2000000)"),
    "title_suspect": ("warning",
                      r"(j.title !~ '[[:alpha:]]{2}' OR j.title ~* '<[a-z/]|https?://|lorem ipsum' "
                      r"OR length(j.title) > 200 OR j.title_norm ~ "
                      r"'^(apply( now)?|read more|learn more|careers?|jobs?|open positions|"
                      r"view (all )?jobs?|test|test (job|position|posting)|job title|untitled)$')"),
    "talent_pool_not_a_job": ("info",
                              r"j.title_norm ~ '(initiativbewerbung|spontaneous application|"
                              r"candidature spontanee|open application|open sollicitatie|"
                              r"general application|talent (pool|community)|spontanansokan)'"),
    "bad_url": ("warning", r"j.url !~* '^https?://[^/[:space:]]+\.[^/[:space:]]+'"),
}


async def field_checks(conn: Any, run_id: int) -> list[Issue]:
    """Missing and impossible values, in one pass over the jobs."""
    conditions = {**MISSING, **{k: c for k, (_, c) in INVALID.items()}}
    columns = ", ".join(f"count(*) FILTER (WHERE {c}) AS {k}" for k, c in conditions.items())
    rows = await conn.fetch(
        f"SELECT s.id, count(*) AS n, {columns} FROM {SCOPE} GROUP BY s.id", run_id)
    issues = []
    total: Counter[str] = Counter()
    for r in rows:
        total.update({k: r[k] for k in ["n", *conditions]})
        for k in MISSING:
            if r["n"] >= MISSING_MIN_JOBS and r[k] >= MISSING_SHARE * r["n"]:
                issues.append(Issue(r["id"], k, "info", r[k], {"jobs": r["n"]}))
        issues += [Issue(r["id"], k, sev, r[k], {"jobs": r["n"]})
                   for k, (sev, _) in INVALID.items() if r[k]]
    n = total["n"]
    for k in conditions:
        if total[k]:
            share = total[k] / n
            severity = INVALID[k][0] if k in INVALID else "warning" if share >= 0.2 else "info"
            issues.append(Issue(None, k, severity, total[k], {"jobs": n, "share": round(share, 4)}))
    return issues


async def run_checks(conn: Any, run_id: int) -> list[Issue]:
    """Did the sources answer, could we read them, did we get as much as they promised?"""
    issues = []
    for r in await conn.fetch(
            "SELECT source_id, count(*) AS n, min(parse_error) AS example FROM captures "
            "WHERE run_id=$1 AND parse_status='error' GROUP BY 1", run_id):
        issues.append(Issue(r["source_id"], "parse_error", "warning", r["n"], {"example": r["example"]}))
    r = await conn.fetchrow(
        "SELECT count(*) AS n, count(*) FILTER (WHERE parse_status='error') AS bad "
        "FROM captures WHERE run_id=$1", run_id)
    if r["bad"]:
        share = r["bad"] / r["n"]
        issues.append(Issue(None, "parse_error", "error" if share > PARSE_ERROR_ERROR else "info",
                            r["bad"], {"captures": r["n"], "share": round(share, 4)}))
    # Candidates that never worked are guesses, so only sources that worked before count here.
    # 'skipped' is our own choice (robots.txt, time budget), not an answer of the site.
    r = await conn.fetchrow(
        """
        WITH known AS (
          SELECT DISTINCT q.source_id AS id FROM requests q JOIN sources s ON s.id=q.source_id
          WHERE q.run_id=$1 AND s.last_ok_at IS NOT NULL AND q.status IN ('done','failed')),
        ok AS (SELECT DISTINCT source_id AS id FROM captures
               WHERE run_id=$1 AND parse_status IN ('ok','empty','pending'))
        SELECT count(*) AS n, count(*) FILTER (WHERE ok.id IS NULL) AS bad
        FROM known LEFT JOIN ok USING (id)
        """, run_id)
    if r["bad"]:
        share = r["bad"] / r["n"]
        issues.append(Issue(None, "source_failed", "error" if share > FAILED_SOURCES_ERROR else "info",
                            r["bad"], {"known_sources": r["n"], "share": round(share, 4)}))
    left = await conn.fetchval("SELECT count(*) FROM requests WHERE run_id=$1 "
                               "AND status IN ('pending','leased')", run_id)
    if left:
        issues.append(Issue(None, "run_not_finished", "warning", left, {}))
    for r in await conn.fetch(
            # Items the parser saw but could not use are "dropped", not lost.
            """
            SELECT source_id, max((meta->>'expected')::int) AS expected,
                   sum(jobs_found + coalesce((meta->>'dropped')::int, 0)) AS found
            FROM captures WHERE run_id=$1 AND parse_status IN ('ok','empty')
              AND page_type<>'detail' GROUP BY 1
            HAVING max((meta->>'expected')::int) <>
                   sum(jobs_found + coalesce((meta->>'dropped')::int, 0))
            """, run_id):
        issues.append(Issue(r["source_id"], "count_differs_from_page", "warning",
                            int(abs(r["expected"] - r["found"])),
                            {"expected": r["expected"], "found": int(r["found"])}))
    for r in await conn.fetch(
            """
            SELECT cur.source_id, cur.job_count AS now, prev.job_count AS before, prev.snapshot_date
            FROM source_snapshots cur JOIN LATERAL (
              SELECT job_count, snapshot_date FROM source_snapshots p
              WHERE p.source_id=cur.source_id AND p.origin='live'
                AND p.snapshot_date < cur.snapshot_date ORDER BY snapshot_date DESC LIMIT 1) prev ON true
            WHERE cur.run_id=$1 AND cur.origin='live' AND prev.job_count >= $2
              AND cur.job_count < prev.job_count * $3::float8
            """, run_id, DROP_MIN_JOBS, DROP_SHARE):
        issues.append(Issue(r["source_id"], "sudden_drop", "warning", r["before"] - r["now"],
                            {"now": r["now"], "before": r["before"],
                             "previous_date": str(r["snapshot_date"])}))
    return issues


async def mirror_checks(conn: Any, run_id: int) -> list[Issue]:
    """Two sources of one company with the same job ids are one board under two addresses."""
    company = await company_groups(conn)
    counts = await conn.fetch(
        f"SELECT s.id, s.kind, s.company_id, array_agg(j.external_id) AS ids FROM {SCOPE} "
        "GROUP BY s.id", run_id)
    boards: dict[tuple[str, int], list[tuple[int, set[str]]]] = {}
    issues = []
    for r in sorted(counts, key=lambda r: r["id"]):
        ids = set(r["ids"])
        seen = boards.setdefault((r["kind"], company[r["company_id"]]), [])
        for other, other_ids in seen:
            common = len(ids & other_ids)
            if common >= MIRROR_SHARE * min(len(ids), len(other_ids)):
                issues.append(Issue(r["id"], "mirror_source", "warning", common, {"same_as": other}))
                break
        else:
            seen.append((r["id"], ids))
    return issues


def _contact_kinds(batch: list[tuple[int, str]]) -> list[tuple[int, str]]:
    patterns = {"email": EMAIL, "phone": PHONE, "labelled_phone": PHONE_LABEL}
    return [(source, kind) for source, text in batch
            for kind, p in patterns.items() if p.search(text)]


async def contact_checks(conn: Any, run_id: int, workers: int = 8) -> list[Issue]:
    """Run the patterns of the cleaning step again on what was stored. Expected result: nothing."""
    loop = asyncio.get_running_loop()
    found: list[tuple[int, str]] = []
    with ProcessPoolExecutor(workers) as ex:
        running: set[asyncio.Future[list[tuple[int, str]]]] = set()
        async with conn.transaction():
            cursor = await conn.cursor(
                f"SELECT s.id, j.title || E'\\n' || coalesce(j.description, '') AS t FROM {SCOPE}", run_id)
            while rows := await cursor.fetch(1000):
                running.add(loop.run_in_executor(ex, _contact_kinds, [(r["id"], r["t"]) for r in rows]))
                if len(running) > workers * 2:
                    done, running = await asyncio.wait(running, return_when="FIRST_COMPLETED")
                    found += [x for f in done for x in f.result()]
            found += [x for part in await asyncio.gather(*running) for x in part]
    by_source: dict[int, Counter[str]] = {}
    for source, kind in found:
        by_source.setdefault(source, Counter())[kind] += 1
    issues = [Issue(s, "contact_data_left", "warning", sum(c.values()), dict(c))
              for s, c in by_source.items()]
    if found:
        issues.append(Issue(None, "contact_data_left", "warning", len(found),
                            dict(Counter(k for _, k in found))))
    return issues


CHECKS = [*MISSING, *INVALID, "parse_error", "source_failed", "run_not_finished",
          "count_differs_from_page", "sudden_drop", "mirror_source", "contact_data_left"]


async def run(pool: asyncpg.Pool, run_key: str) -> list[Issue]:
    async with pool.acquire() as conn:
        run_id = await conn.fetchval("SELECT id FROM runs WHERE run_key=$1", run_key)
        if run_id is None:
            raise SystemExit(f"no run with key {run_key}")
        issues = [*await field_checks(conn, run_id), *await run_checks(conn, run_id),
                  *await mirror_checks(conn, run_id), *await contact_checks(conn, run_id)]
        async with conn.transaction():
            # Two copies of this command may not interleave; other writers keep their own checks.
            await conn.execute("SELECT pg_advisory_xact_lock(2, $1::int)", run_id)
            await conn.execute("DELETE FROM quality_issues WHERE run_id=$1 "
                               "AND check_name = ANY($2::text[])", run_id, CHECKS)
            await conn.executemany(
                "INSERT INTO quality_issues(run_id, source_id, check_name, severity, affected, detail) "
                "VALUES ($1,$2,$3,$4,$5,$6)",
                [(run_id, *i) for i in issues])
    return issues


async def _main() -> int:
    p = argparse.ArgumentParser(description="Data checks after a run")
    p.add_argument("--run-key", required=True)
    run_key = p.parse_args().run_key
    pool = await db.create_pool(4)
    issues = await run(pool, run_key)
    await pool.close()
    whole_run = {i.check: {"severity": i.severity, "affected": i.affected, **i.detail}
                 for i in issues if i.source_id is None}
    per_source = Counter(f"{i.check}:{i.severity}" for i in issues if i.source_id is not None)
    print(json.dumps({"whole_run": whole_run, "sources_with_issue": per_source}, indent=1))
    return int(any(i.severity == "error" and i.source_id is None for i in issues))


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    sys.exit(asyncio.run(_main()))
