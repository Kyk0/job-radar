"""Clean data that was stored before the current rules (pii_body.VERSION) existed.

    python -m jobradar.pipeline.scrub_old            # all steps; start it again after a crash

1. files       every file in var/raw: write the cleaned copy, then point `captures` to it and note
               old -> new name in `raw_rehash`, both in one transaction
2. references  the other places that name raw files (requests, career_checks, parser_checks, parser_attempts)
3. reread      parse the cleaned files again, take the texts from them, compare with the originals
4. pages       working copies of the parser agent (var/parser_agent)
5. jobs        texts of all jobs and snapshots, robots.txt comments
6. delete      old files that nothing names any more; look at var/scrub_differences.json first
7. vacuum      so that old row versions leave the table files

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
from .parse import parse_capture

log = logging.getLogger("jobradar.scrub_old")
BATCH = 300
YOUNG = 600.0
# Newer rules can give the very file that older rules had replaced; then the older note is void.
REPLACED = ("SELECT old_sha, new_sha, version FROM raw_rehash o WHERE new_sha IS DISTINCT FROM old_sha AND NOT EXISTS ("
            "SELECT 1 FROM raw_rehash n WHERE n.new_sha=o.old_sha AND n.version>o.version)")
SHA = re.compile(r"\b[0-9a-f]{64}\b")
STEPS = ("files", "references", "reread", "pages", "jobs", "delete", "vacuum")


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
    except Exception:  # one strange file must not stop the others; it is counted and stays on the list
        log.exception("cannot clean %s", sha)
        return sha, "failed"
    return sha, sha if clean == body else rawstore.write_clean(clean)


def _raw_files() -> dict[str, float]:
    return {p.stem: p.stat().st_mtime for p in rawstore.RAW.glob("??/??/*.zst")}


async def clean_files(pool: asyncpg.Pool, workers: int) -> Counter[str]:
    done = {r[0] for r in await pool.fetch(
        "SELECT old_sha FROM raw_rehash WHERE version=$1 UNION SELECT new_sha FROM raw_rehash "
        "WHERE version=$1 AND new_sha IS NOT NULL "
        # originals that an earlier version replaced and that wait for the delete step
        f"UNION SELECT old_sha FROM ({REPLACED}) r", pii_body.VERSION)}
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
            totals["failed"] += sum(p[1] == "failed" for p in pairs)
            pairs = [p for p in pairs if p[1] not in ("", "failed")]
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
    async with pool.acquire() as c, c.transaction():
        # A process with older rules can store a body again that was replaced long ago.
        names = list((await _mapping(c)).items())
        done_again = await c.execute(
            "UPDATE captures c SET sha256=m.new FROM unnest($1::text[], $2::text[]) AS m(old, new) "
            "WHERE c.sha256=m.old AND c.parse_status<>'pending'", [n[0] for n in names], [n[1] for n in names])
        totals["captures_renamed"] = int(done_again.split()[-1])
    return totals


# ---- 2. references ----------------------------------------------------------------------------------------

async def _mapping(c: Any) -> dict[str, str]:
    """Every old name to its present one, also over several versions of the rules."""
    step: dict[str, str] = {}
    for r in await c.fetch(f"SELECT old_sha, new_sha FROM ({REPLACED}) r WHERE new_sha IS NOT NULL ORDER BY version"):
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


# ---- 6. old files ---------------------------------------------------------------------------------------------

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
    used = {r[0] for r in await pool.fetch("SELECT DISTINCT sha256 FROM captures")}
    old = [(r[0], r[1]) for r in await pool.fetch(
        f"SELECT old_sha, new_sha FROM ({REPLACED}) r")]
    gone = kept = 0
    for sha, new in old:
        path = rawstore.raw_path(sha)
        # A PDF or a picture cannot be checked: a line in the request log is no reason to keep it.
        if sha in (used if new is None else named):
            kept += path.exists()
        elif path.exists():
            path.unlink()
            gone += 1
    return Counter(deleted=gone, still_named=kept)


# ---- 4. working copies of the parser agent -----------------------------------------------------------------

def _clean_page(path: Path) -> bool:
    body = path.read_bytes()
    try:
        clean = pii_body.clean_body(body)
    except pii_body.NotText:  # a PDF advert saved as .html: it cannot be checked
        path.unlink()
        return True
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


# Everything except the texts must be equal; `skills` follow the description.
_SOFT = frozenset({"description", "desc_hash", "simhash", "skills"})


def _read_twice(cap: dict[str, Any], old_sha: str | None) -> dict[str, Any]:
    """Parse the cleaned file, and the original too if it still exists, and compare the two."""
    args = (cap["parser"], cap["url"], cap["page_type"], cap["token"], cap["captured_at"], cap["meta"])
    new = parse_capture(args[0], cap["sha256"], *args[1:])
    rows = json.loads(new.get("rows") or "[]")
    differs: set[str] = set()
    compared = bool(old_sha) and rawstore.raw_path(str(old_sha)).exists()
    if compared:
        old = parse_capture(args[0], str(old_sha), *args[1:])
        differs = {k for k in ("status", "error", "n", "complete", "next", "company", "expected")
                   if old.get(k) != new.get(k)}
        for x, y in zip(json.loads(old.get("rows") or "[]"), rows, strict=False):
            differs |= {k for k in x if k not in _SOFT and x[k] != y[k]}
    keep = ("external_id", "title", "title_norm", "location_raw", "location_norm", "department", "description",
            "desc_hash", "simhash", "skills")
    return {"id": cap["id"], "rows": json.dumps([{k: r[k] for k in keep} for r in rows]), "jobs": len(rows),
            "status": new["status"], "compared": compared, "differs": sorted(differs)}


_REREAD_JOBS = """
WITH r AS (SELECT * FROM jsonb_to_recordset($1::text::jsonb) AS t(external_id text, title text, title_norm text,
  location_raw text, location_norm text, department text, description text, desc_hash text, simhash bigint,
  skills text[]))
UPDATE jobs j SET
  title=CASE WHEN {hurt_title} THEN r.title ELSE j.title END,
  title_norm=CASE WHEN {hurt_title} THEN r.title_norm ELSE j.title_norm END,
  location_raw=CASE WHEN {hurt_place} THEN r.location_raw ELSE j.location_raw END,
  location_norm=CASE WHEN {hurt_place} THEN r.location_norm ELSE j.location_norm END,
  department=CASE WHEN j.department LIKE '%removed]%' THEN coalesce(r.department, j.department) ELSE j.department END,
  description=coalesce(r.description, j.description), desc_hash=coalesce(r.desc_hash, j.desc_hash),
  simhash=coalesce(r.simhash, j.simhash),
  skills=CASE WHEN r.description IS NULL THEN j.skills ELSE coalesce(r.skills, '{{}}') END
FROM r WHERE j.source_id=$2 AND j.external_id=r.external_id AND j.last_seen_at=$3
  AND (j.description IS DISTINCT FROM coalesce(r.description, j.description)
       OR concat(j.title, j.location_raw, j.department) LIKE '%removed]%')
""".format(hurt_title="j.title LIKE '%removed]%'",
           hurt_place="j.location_raw LIKE '%removed]%' AND r.location_raw IS NOT NULL")
_REREAD_SNAPSHOTS = """
WITH r AS (SELECT * FROM jsonb_to_recordset($1::text::jsonb) AS t(external_id text, title text, location_raw text,
  desc_hash text))
UPDATE job_snapshots p SET title=r.title, location_raw=r.location_raw, desc_hash=r.desc_hash
FROM r, jobs j WHERE j.source_id=$2 AND j.external_id=r.external_id AND p.job_id=j.id AND p.capture_id=$3
  AND (p.title, p.location_raw, p.desc_hash) IS DISTINCT FROM (r.title, r.location_raw, r.desc_hash)
"""


async def reread(pool: asyncpg.Pool, workers: int) -> Counter[str]:
    """Take the texts again from the cleaned files, so titles that older rules damaged come back.

    Not parse_pending: that would open closed jobs again and add requests to runs that are over. While
    the originals exist this is also the proof that cleaning changed nothing else, for every capture."""
    caps = [dict(r) for r in await pool.fetch(
        "SELECT c.id, c.source_id, c.sha256, c.url, c.page_type, c.captured_at, c.meta, s.token, "
        "coalesce(c.meta->>'parser', s.parser) AS parser FROM captures c JOIN sources s ON s.id=c.source_id "
        "WHERE s.status<>'disabled' AND c.parse_status IN ('ok','empty','error') "
        "AND c.sha256 IN (SELECT new_sha FROM raw_rehash) ORDER BY c.captured_at, c.id")]
    old: dict[str, str] = {}
    for r in await pool.fetch("SELECT new_sha, old_sha FROM raw_rehash WHERE new_sha<>old_sha ORDER BY 1, 2"):
        if r[0] not in old and rawstore.raw_path(r[1]).exists():
            old[r[0]] = r[1]
    out: Counter[str] = Counter()
    wrong: list[dict[str, Any]] = []
    loop = asyncio.get_running_loop()
    gate = asyncio.Semaphore(workers * 2)

    async def one(ex: ProcessPoolExecutor, cap: dict[str, Any]) -> None:
        async with gate:
            r = await loop.run_in_executor(ex, _read_twice, cap, old.get(cap["sha256"]))
            async with pool.acquire() as c, c.transaction():
                # The lock of parse.store_result: a crawl may write jobs of the same source.
                await c.execute("SELECT pg_advisory_xact_lock(1, $1::int)", cap["source_id"] % 2**31)
                n = await c.execute(_REREAD_JOBS, r["rows"], cap["source_id"], cap["captured_at"])
                m = await c.execute(_REREAD_SNAPSHOTS, r["rows"], cap["source_id"], cap["id"])
            out.update(captures=1, compared=r["compared"], different=bool(r["differs"]), jobs_read=r["jobs"],
                       jobs_changed=int(n.split()[-1]), snapshots_changed=int(m.split()[-1]))
            if out["captures"] % 5000 == 0:
                log.info("%s of %d", dict(out), len(caps))
            if r["differs"]:
                wrong.append({"capture": cap["id"], "parser": cap["parser"], "fields": r["differs"]})

    with ProcessPoolExecutor(workers) as ex:
        await asyncio.gather(*[one(ex, cap) for cap in caps])
    (VAR / "scrub_differences.json").write_text(json.dumps(wrong))  # ids and field names only
    return out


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
    for r in await pool.fetch(
            "SELECT id, url FROM requests WHERE url ~* '(@|%40)[a-z0-9-]+\\.[a-z]{2,}' AND status<>'pending'"):
        if (url := pii_body.clean_url(r["url"])) != r["url"]:  # the id keeps the address of the log line unique
            await pool.execute("UPDATE requests SET url=$2 WHERE id=$1", r["id"], f"{url}#{r['id']}")
            out["request_urls"] += 1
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
    p.add_argument("--steps", nargs="+", choices=STEPS, default=list(STEPS))
    p.add_argument("--workers", type=int, default=20)
    p.add_argument("--full", action="store_true", help="VACUUM FULL: locks the tables, never during a crawl")
    a = p.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    await db.migrate()
    pool = await db.create_pool(12)
    work: dict[str, Callable[[], Any]] = {
        "files": lambda: clean_files(pool, a.workers), "references": lambda: update_references(pool),
        "delete": lambda: delete_old(pool), "pages": lambda: clean_pages(a.workers),
        "reread": lambda: reread(pool, a.workers), "jobs": lambda: clean_texts(pool, a.workers),
        "vacuum": lambda: vacuum(pool, a.full)}
    for step in a.steps:
        started = time.monotonic()
        out = await work[step]()
        log.info("%s: %s in %.0f s", step, dict(out), time.monotonic() - started)
    await pool.close()


if __name__ == "__main__":
    asyncio.run(main())
