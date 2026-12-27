"""Clean data that was stored before the current rules (pii_body.VERSION) existed.

    python -m jobradar.pipeline.scrub_old            # all steps; start it again after a crash

1. files       every file in var/raw: write the cleaned copy, then point `captures` to it and note
               old -> new name in `raw_rehash`, both in one transaction
2. references  the other places that name raw files (requests, career_checks, parser_checks, parser_attempts)
3. delete      old files that nothing names any more
4. pages       working copies of the parser agent (var/parser_agent)
5. jobs        texts of all jobs and snapshots, robots.txt comments
6. vacuum      so that old row versions leave the table files

It may run during a crawl: captures that still wait for the parser and files younger than ten minutes
are left for the next start.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import re
import time
from collections import Counter
from collections.abc import Callable, Iterable
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Any

import asyncpg

from .. import db, pii_body, rawstore
from .. import text as T
from ..config import VAR
from ..crawler.robots import only_rules

log = logging.getLogger("jobradar.scrub_old")
BATCH = 300
YOUNG = 600.0
SHA = re.compile(r"\b[0-9a-f]{64}\b")
STEPS = ("files", "references", "delete", "pages", "jobs", "vacuum")


# ---- 1. raw files --------------------------------------------------------------------------------------

def _clean_file(sha: str) -> tuple[str, str | None]:
    try:
        body = rawstore.load(sha)
    except FileNotFoundError:
        return sha, ""  # deleted in the meantime by the daily clean-up
    try:
        clean = pii_body.clean_body(body)
    except pii_body.NotText:
        return sha, None
    return sha, sha if clean == body else rawstore.write_clean(clean)


def _raw_files() -> dict[str, float]:
    return {p.stem: p.stat().st_mtime for p in rawstore.RAW.glob("??/??/*.zst")}


async def clean_files(pool: asyncpg.Pool, workers: int) -> Counter[str]:
    done = {r[0] for r in await pool.fetch(
        "SELECT old_sha FROM raw_rehash WHERE version=$1 UNION SELECT new_sha FROM raw_rehash "
        "WHERE version=$1 AND new_sha IS NOT NULL", pii_body.VERSION)}
    waiting = {r[0] for r in await pool.fetch("SELECT sha256 FROM captures WHERE parse_status='pending'")}
    files = await asyncio.to_thread(_raw_files)
    limit = time.time() - YOUNG
    todo = sorted(s for s, t in files.items() if s not in done and s not in waiting and t < limit)
    log.info("%d files, %d to clean", len(files), len(todo))
    totals: Counter[str] = Counter()
    loop = asyncio.get_running_loop()
    with ProcessPoolExecutor(workers) as ex:
        for i in range(0, len(todo), BATCH):
            rawstore.check_disk()
            pairs = await asyncio.gather(*[loop.run_in_executor(ex, _clean_file, s) for s in todo[i:i + BATCH]])
            pairs = [p for p in pairs if p[1] != ""]
            async with pool.acquire() as c, c.transaction():
                changed = [p for p in pairs if p[1] and p[0] != p[1]]
                await c.execute(
                    "UPDATE captures c SET sha256=m.new FROM unnest($1::text[], $2::text[]) AS m(old, new) "
                    "WHERE c.sha256=m.old AND c.parse_status<>'pending'",
                    [p[0] for p in changed], [p[1] for p in changed])
                await c.executemany(
                    "INSERT INTO raw_rehash(old_sha, version, new_sha) VALUES ($1,$2,$3) ON CONFLICT DO NOTHING",
                    [(old, pii_body.VERSION, new) for old, new in pairs])
            totals.update(files=len(pairs), changed=len(changed), not_text=sum(p[1] is None for p in pairs))
            if i // BATCH % 10 == 0:
                log.info("%s of %d", dict(totals), len(todo))
    return totals


# ---- 2. references ----------------------------------------------------------------------------------------

async def _mapping(c: Any) -> dict[str, str]:
    """Every old name to its present one, also over several versions of the rules."""
    step: dict[str, str] = {}
    for r in await c.fetch("SELECT old_sha, new_sha FROM raw_rehash WHERE new_sha<>old_sha ORDER BY version"):
        step[r[0]] = r[1]

    def last(sha: str) -> str:
        seen = {sha}
        while sha in step and step[sha] not in seen:
            sha = step[sha]
            seen.add(sha)
        return sha
    return {old: last(old) for old in step}


def _rename(value: Any, names: dict[str, str]) -> Any:
    return json.loads(SHA.sub(lambda m: names.get(m[0], m[0]), json.dumps(value)))


REFERENCES = [("requests", "id", ["meta"], "purpose LIKE 'career%'"),
              ("career_checks", "company_id", ["pages"], "true"),
              ("parser_checks", "site || '/' || kind", ["train_hashes", "test_hashes", "result"], "true"),
              ("parser_attempts", "id", ["train_result", "holdout_result", "reference_result"], "true")]


async def update_references(pool: asyncpg.Pool) -> Counter[str]:
    out: Counter[str] = Counter()
    async with pool.acquire() as c, c.transaction():
        names = await _mapping(c)
        merged = [n for n, k in Counter(names.values()).items() if k > 1]
        out["old files that became equal"] = sum(k for k in Counter(names.values()).values() if k > 1)
        for table, key, columns, where in REFERENCES:
            if not await c.fetchval("SELECT to_regclass($1) IS NOT NULL", table):
                continue
            for r in await c.fetch(f"SELECT {key} AS key, {', '.join(columns)} FROM {table} WHERE {where} FOR UPDATE"):
                new = [_rename(r[column], names) for column in columns]
                if new != [r[column] for column in columns]:
                    sets = ", ".join(f"{column}=${i + 2}" for i, column in enumerate(columns))
                    await c.execute(f"UPDATE {table} SET {sets} WHERE {key}=$1", r["key"], *new)
                    out[table] += 1
    if merged:
        log.info("%d cleaned files stand for several old ones", len(merged))
    return out


# ---- 3. old files ---------------------------------------------------------------------------------------------

async def _named(pool: asyncpg.Pool) -> set[str]:
    """Every raw file that some table still names."""
    out = {r[0] for r in await pool.fetch("SELECT DISTINCT sha256 FROM captures")}
    for table, _, columns, where in REFERENCES:
        if await pool.fetchval("SELECT to_regclass($1) IS NOT NULL", table):
            text = " || ' ' || ".join(f"coalesce({c}::text, '')" for c in columns)
            for r in await pool.fetch(f"SELECT {text} FROM {table} WHERE {where}"):
                out.update(SHA.findall(r[0]))
    return out


async def delete_old(pool: asyncpg.Pool) -> Counter[str]:
    named = await _named(pool)
    old = [r[0] for r in await pool.fetch(
        "SELECT old_sha FROM raw_rehash o WHERE new_sha IS DISTINCT FROM old_sha AND NOT EXISTS ("
        "  SELECT 1 FROM raw_rehash n WHERE n.new_sha=o.old_sha AND n.version>=o.version)")]
    gone = kept = 0
    for sha in old:
        path = rawstore.raw_path(sha)
        if sha in named:
            kept += path.exists()
        elif path.exists():
            path.unlink()
            gone += 1
    return Counter(deleted=gone, still_named=kept)


# ---- 4. working copies of the parser agent -----------------------------------------------------------------

def _clean_page(path: Path) -> bool:
    body = path.read_bytes()
    clean = pii_body.clean_body(body)
    if clean == body:
        return False
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(clean)
    tmp.replace(path)
    return True


def _page_files() -> list[Path]:
    files = [p for p in (VAR / "parser_agent").rglob("*") if p.is_file() and not p.is_symlink()]
    return [p for p in files if p.suffix in (".html", ".json", ".txt", ".md", ".xml", ".log")]


async def clean_pages(workers: int) -> Counter[str]:
    files = await asyncio.to_thread(_page_files)
    loop = asyncio.get_running_loop()
    with ProcessPoolExecutor(workers) as ex:
        done = await asyncio.gather(*[loop.run_in_executor(ex, _clean_page, p) for p in files])
    return Counter(pages=len(files), changed=sum(done))


# ---- 5. texts in the database ---------------------------------------------------------------------------------

def _clean_job(row: tuple[Any, ...]) -> tuple[Any, ...] | None:
    ident, title, location, department, description, desc_hash, simhash, skills, title_norm, location_norm = row
    new_title = " ".join(T.scrub_title(title).split())[:400]
    new_location = T.scrub_title(location) if location else location
    new_department = T.scrub_title(department) if department else department
    new_text = T.scrub_pii(description) if description else description
    if new_text != description:
        desc_hash, simhash = T.desc_hash(new_text), T.simhash(new_text)
        skills = T.detect_skills(new_title + "\n" + new_text)
    if new_title != title:
        title_norm = T.norm_title(new_title)
    if new_location != location:
        location_norm = T.norm_location(new_location)
    new = (ident, new_title, new_location, new_department, new_text, desc_hash, simhash, skills, title_norm,
           location_norm)
    return None if new == row else new


def _clean_jobs(rows: list[tuple[Any, ...]]) -> list[tuple[Any, ...]]:
    return [new for row in rows if (new := _clean_job(row))]


async def reparse(pool: asyncpg.Pool, workers: int) -> Counter[str]:
    """Read every capture again, so titles that older rules damaged come back from the raw files."""
    from .parse import parse_pending

    # Only what is settled: a running crawl keeps its own pending captures.
    n = await pool.execute(
        "UPDATE captures c SET parse_status='pending' FROM sources s, runs r WHERE s.id=c.source_id AND r.id=c.run_id "
        "AND s.status<>'disabled' AND c.parse_status IN ('ok','empty','error') AND r.status<>'running' "
        "AND c.parsed_at < (SELECT max(done_at) FROM raw_rehash WHERE version=$1)", pii_body.VERSION)
    totals = await parse_pending(pool, workers=workers)
    return Counter(reparse=int(n.split()[-1]), **totals)


async def clean_jobs(pool: asyncpg.Pool, workers: int) -> Counter[str]:
    out: Counter[str] = Counter()
    loop = asyncio.get_running_loop()
    top = await pool.fetchval("SELECT coalesce(max(id), 0) FROM jobs")
    step = 500
    gate = asyncio.Semaphore(workers * 2)

    async def part(ex: ProcessPoolExecutor, low: int) -> None:
        async with gate:
            rows = [tuple(r) for r in await pool.fetch(
                "SELECT id, title, location_raw, department, description, desc_hash, simhash, skills, title_norm, "
                "location_norm FROM jobs WHERE id>=$1 AND id<$2", low, low + step)]
            new = await loop.run_in_executor(ex, _clean_jobs, rows)
            if new:
                old = {r[0]: (r[4], r[1]) for r in rows}
                await pool.executemany(
                    "UPDATE jobs SET title=$2, location_raw=$3, department=$4, description=$5, desc_hash=$6, "
                    "simhash=$7, skills=$8, title_norm=$9, location_norm=$10 "
                    # A crawl may have written a newer text since we read the row: then leave it.
                    "WHERE id=$1 AND description IS NOT DISTINCT FROM $11 AND title=$12",
                    [(*n, *old[n[0]]) for n in new])
            out.update(jobs=len(rows), jobs_changed=len(new))

    with ProcessPoolExecutor(workers) as ex:
        await asyncio.gather(*[part(ex, low) for low in range(0, top + 1, step)])
    return out


async def _clean_column(pool: asyncpg.Pool, table: str, keys: Iterable[str], column: str,
                        clean: Callable[[str], str]) -> int:
    """Short columns with few suspicious values: look only at rows with an @ or many digits."""
    names = list(keys)
    where = " AND ".join(f"{k}=${i + 2}" for i, k in enumerate(names))
    n = 0
    for r in await pool.fetch(f"SELECT {', '.join(names)}, {column} AS value FROM {table} "
                              f"WHERE {column} ~ '@|[0-9][^a-zA-Z]*[0-9][^a-zA-Z]*[0-9][^a-zA-Z]*[0-9]'"):
        new = clean(r["value"])
        if new != r["value"]:
            await pool.execute(f"UPDATE {table} SET {column}=$1 WHERE {where}", new, *[r[k] for k in names])
            n += 1
    return n


async def clean_texts(pool: asyncpg.Pool, workers: int) -> Counter[str]:
    out = await clean_jobs(pool, workers)
    out["snapshot_titles"] = await _clean_column(
        pool, "job_snapshots", ("job_id", "snapshot_date", "origin"), "title", T.scrub_title)
    out["snapshot_places"] = await _clean_column(
        pool, "job_snapshots", ("job_id", "snapshot_date", "origin"), "location_raw", T.scrub_title)
    await pool.execute(  # a snapshot of the last capture shows the text that the job has now
        "UPDATE job_snapshots p SET desc_hash=j.desc_hash FROM jobs j WHERE p.job_id=j.id "
        "AND p.captured_at=j.last_seen_at AND p.desc_hash IS NOT NULL AND p.desc_hash IS DISTINCT FROM j.desc_hash")
    robots = 0
    async with pool.acquire() as c, c.transaction():
        for r in await c.fetch("SELECT host, body FROM robots WHERE body<>''"):
            if (new := only_rules(r["body"])) != r["body"]:
                await c.execute("UPDATE robots SET body=$2 WHERE host=$1", r["host"], new)
                robots += 1
    out["robots"] = robots
    return out


async def vacuum(pool: asyncpg.Pool, full: bool) -> Counter[str]:
    tables = ["jobs", "job_snapshots", "captures", "requests", "robots", "career_checks", "parser_attempts",
              "parser_checks"]
    async with pool.acquire() as c:
        for t in tables:
            log.info("vacuum %s", t)
            await c.execute(f"VACUUM ({'FULL, ' if full else ''}ANALYZE) {t}", timeout=7200)
    return Counter(tables=len(tables))


async def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--steps", nargs="+", choices=[*STEPS, "reparse"], default=list(STEPS))
    p.add_argument("--workers", type=int, default=20)
    p.add_argument("--full", action="store_true", help="VACUUM FULL: locks the tables, never during a crawl")
    a = p.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    await db.migrate()
    pool = await db.create_pool(12)
    work: dict[str, Callable[[], Any]] = {
        "files": lambda: clean_files(pool, a.workers), "references": lambda: update_references(pool),
        "delete": lambda: delete_old(pool), "pages": lambda: clean_pages(a.workers),
        "reparse": lambda: reparse(pool, a.workers), "jobs": lambda: clean_texts(pool, a.workers),
        "vacuum": lambda: vacuum(pool, a.full)}
    for step in a.steps:
        started = time.monotonic()
        out = await work[step]()
        log.info("%s: %s in %.0f s", step, dict(out), time.monotonic() - started)
    await pool.close()


if __name__ == "__main__":
    asyncio.run(main())
