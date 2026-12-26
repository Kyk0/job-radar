"""Load old copies of job boards from Common Crawl as snapshots with their real capture date.

    python -m jobradar.archive.loader --companies 50        # listings of the first 50 companies
    python -m jobradar.archive.loader --details             # job pages that repost checks need
    python -m jobradar.archive.loader --finalize            # only rebuild source_snapshots

How it works
* var/discovery/captures.csv.zst says where every archived page lies: WARC file, offset, length.
  One HTTP range request per page fetches exactly that record. Neighbouring records are not joined:
  the records we need are spread over tens of thousands of files, so there is almost nothing to join.
* The limit of one request per second is far below the number of archived pages, so companies are
  taken in a fixed pseudo-random order (hash of the token). That makes the loaded companies a sample
  and not "the ones starting with A", and a later run with a higher --companies continues the list.
* Each monthly crawl is one row in `runs` (archive:CC-MAIN-...). Requests use the same queue tables
  and the same host_state limit as the live crawler, but this module only leases rows of its own
  runs. Killing it at any point is safe: the next start returns leased rows to the queue.
* Pages are parsed while the download goes on. If the first page of a company turns out to be
  one page of many, its other pages are skipped, because an incomplete listing can never show that
  a job was gone. The same happens after two pages without any job. This favours companies with
  shorter job lists (Greenhouse: up to 50 jobs,
  Teamtailor: up to 20), which is a known bias.
"""

from __future__ import annotations

import argparse
import asyncio
import gzip
import hashlib
import io
import json
import logging
import re
import signal
import time
from collections import defaultdict
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlsplit

import asyncpg
import httpx
from warcio.archiveiterator import ArchiveIterator

from .. import rawstore
from ..config import VAR, settings
from ..crawler.engine import backoff, enqueue, retry_after_seconds
from ..db import create_pool
from ..discovery.candidates import read_captures
from ..pipeline import parse, runs

log = logging.getLogger("jobradar.archive")

HOST = "data.commoncrawl.org"
BASE = f"https://{HOST}/"
CAPTURES = VAR / "discovery" / "captures.csv.zst"
LOCK_ID = 727010  # advisory lock: one loader at a time
MAX_ATTEMPTS = 5
MAX_ERRORS_IN_A_ROW = 10
INFLIGHT = 4
BLOCK = 60  # companies whose pages are queued together
MIN_CRAWLS = 3
PER_COMPANY = 8
COMPANIES = 1500

# How often a platform comes up in the company order. Recruitee pages carry the full text of every
# job and Greenhouse pages the publish date, so they get more places. Workable is absent because its
# archived pages are empty shells filled by JavaScript.
WEIGHTS = {"greenhouse": 5, "recruitee": 5, "personio": 2, "ashby": 2, "teamtailor": 1, "lever_eu": 1,
           "lever": 1}
CASE_SENSITIVE = {"lever", "lever_eu"}
DETAIL_KINDS = {"greenhouse", "personio", "teamtailor", "lever_eu"}


@dataclass(frozen=True, slots=True)
class Page:
    """One archived page and where its record lies."""

    kind: str
    token: str
    page_type: str
    external_id: str
    url: str
    timestamp: str
    filename: str
    offset: int
    length: int
    crawl: str

    @property
    def record_url(self) -> str:
        """The address of the record. The part after # is not sent; it keeps the row unique."""
        return f"{BASE}{self.filename}#{self.offset}-{self.length}"


def token_key(kind: str, token: str) -> tuple[str, str]:
    """What identifies a board. Personio serves one tenant under .de and .com with the same job ids."""
    if kind == "personio":
        token = re.sub(r"\.(?:de|com)$", "", token.casefold())
    return kind, token if kind in CASE_SENSITIVE else token.casefold()


def read_pages() -> Iterator[Page]:
    for r in read_captures(CAPTURES):
        if r["kind"] not in WEIGHTS or r["partial"] == "1":
            continue
        yield Page(r["kind"], r["token"], r["page_type"], r["external_id"], r["url"], r["timestamp"],
                   r["filename"], int(r["offset"]), int(r["length"]), r["crawl"])


def listing_rank(p: Page) -> int | None:
    """How good a page is as a full job list. None = not usable, higher = better."""
    parts = urlsplit(p.url)
    path = parts.path.lower()
    if p.kind == "recruitee":  # every page of the site carries the whole list
        return {"listing": 2, "detail": 1}.get(p.page_type)
    if "/embed/" in path:  # robots.txt of the live site forbids it
        return None
    if p.page_type == "feed":
        usable = {"greenhouse": path.rstrip("/").endswith("/jobs"), "ashby": True,
                  "lever": "mode=json" in parts.query, "lever_eu": "mode=json" in parts.query}
        return 3 if usable.get(p.kind) else None
    if p.page_type != "listing":
        return None
    if p.kind == "personio" and "language=" in parts.query:
        return None  # a language can hide positions
    if p.kind == "teamtailor" and path.rstrip("/") != "/jobs":
        return None  # language versions list other jobs
    return 1 if parts.query else 2


def parser_name(p: Page) -> str:
    return p.kind if p.page_type == "feed" else f"archive_{p.kind}"


def spread(crawls: list[str], n: int) -> list[str]:
    """Pick n crawls evenly over time, always with the first and the last one."""
    crawls = sorted(crawls)
    if len(crawls) <= n:
        return crawls
    return [crawls[round(i * (len(crawls) - 1) / (n - 1))] for i in range(n)]


def plan(pages: Iterable[Page], sources: dict[tuple[str, str], int], per_company: int,
         ) -> list[tuple[int, list[Page]]]:
    """Companies in loading order, each with one page per chosen crawl, newest first."""
    best: dict[tuple[str, str], dict[str, tuple[int, str, Page]]] = defaultdict(dict)
    for p in pages:
        key = token_key(p.kind, p.token)
        rank = listing_rank(p)
        if rank is None or key not in sources:
            continue
        old = best[key].get(p.crawl)
        if old is None or (rank, p.timestamp) > old[:2]:
            best[key][p.crawl] = (rank, p.timestamp, p)
    by_kind: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for key, found in best.items():
        if len(found) >= MIN_CRAWLS:
            by_kind[key[0]].append(key)
    order = []
    for kind, keys in by_kind.items():
        keys.sort(key=lambda k: hashlib.md5(":".join(k).encode()).hexdigest())
        order += [((i + 0.5) / WEIGHTS[kind], kind, key) for i, key in enumerate(keys)]
    order.sort()
    return [(sources[key], [best[key][c][2] for c in reversed(spread(list(best[key]), per_company))])
            for _, _, key in order]


def to_request(source_id: int, p: Page) -> dict[str, Any]:
    return {"source_id": source_id, "host_key": HOST, "url": p.record_url, "purpose": "archive",
            "meta": {"page_url": p.url, "page_type": "detail" if p.page_type == "detail"
                     and p.kind != "recruitee" else p.page_type if p.page_type == "feed" else "listing",
                     "parser": parser_name(p), "crawl": p.crawl, "filename": p.filename,
                     "offset": p.offset, "length": p.length}}


@dataclass(frozen=True, slots=True)
class Record:
    url: str
    captured_at: datetime
    body: bytes
    content_type: str | None
    truncated: str | None


def read_record(data: bytes) -> Record:
    """Unpack one gzipped WARC record. The date is copied as it is, never changed."""
    for rec in ArchiveIterator(io.BytesIO(data)):
        if rec.rec_type != "response":
            break
        if rec.http_headers.get_statuscode() != "200":
            raise ValueError(f"archived status {rec.http_headers.get_statuscode()}")
        head = rec.rec_headers
        return Record(
            url=head.get_header("WARC-Target-URI"),
            captured_at=datetime.fromisoformat(head.get_header("WARC-Date").replace("Z", "+00:00")),
            body=rec.content_stream().read(),
            content_type=rec.http_headers.get_header("Content-Type"),
            truncated=head.get_header("WARC-Truncated"),
        )
    raise ValueError("no response record")


class Loader:
    def __init__(self, pool: asyncpg.Pool, deadline: datetime | None = None,
                 max_records: int | None = None, crawls: list[str] | None = None) -> None:
        self.pool = pool
        self.deadline = deadline
        self.left = max_records
        self.crawls = crawls  # None = all
        self.run_ids: dict[str, int] = {}
        self.stopping = asyncio.Event()
        self.errors_in_a_row = 0
        self.fetched = 0
        self.client = httpx.AsyncClient(
            headers={"User-Agent": settings.user_agent, "Accept-Encoding": "identity"},
            timeout=httpx.Timeout(90, connect=15),
        )

    async def open_runs(self) -> int:
        """Find the runs of earlier starts and give back what a dead process had leased."""
        rows = await self.pool.fetch(
            "SELECT id, run_key FROM runs WHERE kind='archive' "
            "AND ($1::text[] IS NULL OR split_part(run_key, ':', 2) = ANY($1))", self.crawls)
        self.run_ids = {r["run_key"].removeprefix("archive:"): r["id"] for r in rows}
        tag = await self.pool.execute(
            "UPDATE requests SET status='pending', lease_until=NULL "
            "WHERE run_id = ANY($1::bigint[]) AND status='leased'", list(self.run_ids.values()))
        return int(tag.split()[-1])

    async def add(self, wanted: list[tuple[int, Page]]) -> int:
        by_crawl: dict[str, list[dict[str, Any]]] = defaultdict(list)
        added = 0
        # One round = one page per company, so the rows are queued in the order they are given.
        for source_id, p in wanted:
            by_crawl[p.crawl].append(to_request(source_id, p))
        for crawl, rows in by_crawl.items():
            if crawl not in self.run_ids:
                self.run_ids[crawl] = await runs.get_run(self.pool, "archive", f"archive:{crawl}")
            new = await enqueue(self.pool, self.run_ids[crawl], rows)
            added += new
            if new:  # a run that was finished before has work again
                await self.pool.execute("UPDATE runs SET status='running', finished_at=NULL "
                                        "WHERE id=$1 AND status<>'running'", self.run_ids[crawl])
        return added

    def time_left(self) -> bool:
        return not self.stopping.is_set() and self.left != 0 and (
            self.deadline is None or datetime.now(UTC) < self.deadline)

    # ---- fetch ----

    async def _slot(self) -> None:
        """The same reservation as in crawler/engine.py: one limit for all processes."""
        wait = await self.pool.fetchval(
            """
            INSERT INTO host_state AS h (host_key, interval_s, next_slot)
            VALUES ($1, 1.0, clock_timestamp() + interval '1 second')
            ON CONFLICT (host_key) DO UPDATE SET next_slot =
              greatest(h.next_slot, clock_timestamp(), coalesce(h.blocked_until, '-infinity'))
              + make_interval(secs => h.interval_s)
            RETURNING extract(epoch FROM
              next_slot - make_interval(secs => interval_s) - clock_timestamp())::float8
            """, HOST)
        if wait and wait > 0:
            await asyncio.sleep(wait)

    async def _claim(self) -> asyncpg.Record | None:
        ids = list(self.run_ids.values())
        # A company whose list does not fit on one page can never give a complete snapshot.
        await self.pool.execute(
            """
            UPDATE requests q SET status='skipped', error='listing is not complete', finished_at=now()
            WHERE run_id = ANY($1::bigint[]) AND status='pending' AND meta->>'page_type'<>'detail'
              AND EXISTS (SELECT 1 FROM captures c WHERE c.source_id=q.source_id
                AND c.origin='archive' AND c.page_type<>'detail' AND c.parse_status='ok'
                AND c.meta->>'complete'='false')
            """, ids)
        # Boards that are empty again and again only cost requests: two empty pages are enough.
        await self.pool.execute(
            """
            UPDATE requests q SET status='skipped', error='no jobs on two pages', finished_at=now()
            WHERE run_id = ANY($1::bigint[]) AND status='pending' AND meta->>'page_type'<>'detail'
              AND (SELECT count(*) >= 2 AND count(*) = count(*) FILTER (WHERE c.parse_status='empty')
                   FROM captures c WHERE c.source_id=q.source_id AND c.origin='archive'
                     AND c.page_type<>'detail')
            """, ids)
        return await self.pool.fetchrow(
            """
            UPDATE requests q SET status='leased', attempts=q.attempts+1,
                   lease_until=now()+interval '5 minutes'
            FROM (SELECT id FROM requests WHERE run_id = ANY($1::bigint[]) AND status='pending'
                    AND next_attempt_at<=now()
                  ORDER BY attempts, id LIMIT 1 FOR UPDATE SKIP LOCKED) c
            WHERE q.id=c.id RETURNING q.*
            """, ids)

    async def _pending(self) -> int:
        return int(await self.pool.fetchval(
            "SELECT count(*) FROM requests WHERE run_id = ANY($1::bigint[]) AND status='pending'",
            list(self.run_ids.values())))

    async def fetch_queue(self) -> None:
        """Work on the queue until it is empty, the time is over or the host refuses us."""
        inflight: set[asyncio.Task[None]] = set()
        while self.time_left():
            rawstore.check_disk()
            row = await self._claim()
            if row is None:
                if inflight:
                    _, inflight = await asyncio.wait(inflight, return_when="FIRST_COMPLETED")
                elif await self._pending():
                    await asyncio.sleep(2)  # only retries are left and they have to wait
                else:
                    break
                continue
            await self._slot()
            if self.left is not None:
                self.left -= 1
            inflight.add(asyncio.create_task(self._fetch(row)))
            if len(inflight) >= INFLIGHT:
                done, inflight = await asyncio.wait(inflight, return_when="FIRST_COMPLETED")
                for t in done:
                    t.result()
        if inflight:
            await asyncio.gather(*inflight)

    async def _fetch(self, row: asyncpg.Record) -> None:
        meta = row["meta"]
        first, length = meta["offset"], meta["length"]
        started, t0 = datetime.now(UTC), time.monotonic()
        status, error, asked, data, record = None, None, None, b"", None
        try:
            r = await self.client.get(BASE + meta["filename"],
                                      headers={"Range": f"bytes={first}-{first + length - 1}"})
            status, data = r.status_code, r.content
            asked = retry_after_seconds(r.headers.get("retry-after"))
            if status != 206:
                error = f"HTTP {status}"
            elif len(data) != length:
                error, status = f"got {len(data)} of {length} bytes", None
        except httpx.HTTPError as e:
            error = f"{type(e).__name__}: {e}"[:300]
        elapsed = int((time.monotonic() - t0) * 1000)
        retry = error is not None and status not in (404, 416) and row["attempts"] < MAX_ATTEMPTS
        if error is None:
            try:
                record = await asyncio.to_thread(read_record, data)
                sha = await asyncio.to_thread(rawstore.save, record.body)
            except (ValueError, gzip.BadGzipFile, AttributeError) as e:
                error = f"bad record: {e}"[:300]
        self.errors_in_a_row = self.errors_in_a_row + 1 if status != 206 else 0
        if self.errors_in_a_row >= MAX_ERRORS_IN_A_ROW:
            log.error("%d errors in a row, giving up for now: %s", self.errors_in_a_row, error)
            self.stopping.set()
        async with self.pool.acquire() as c, c.transaction():
            await c.execute(
                "INSERT INTO request_attempts(request_id, attempt, started_at, elapsed_ms, http_status, "
                "bytes, error) VALUES ($1,$2,$3,$4,$5,$6,$7) ON CONFLICT DO NOTHING",
                row["id"], row["attempts"], started, elapsed, status, len(data), error)
            if record is not None:
                cap = {"parser": meta["parser"], "record": row["url"].removeprefix(BASE)}
                if record.truncated:
                    cap["truncated"] = record.truncated
                await c.execute(
                    "INSERT INTO captures(source_id, run_id, request_id, origin, archive_name, page_type, "
                    "url, captured_at, sha256, bytes, content_type, meta) "
                    "VALUES ($1,$2,$3,'archive',$4,$5,$6,$7,$8,$9,$10,$11) ON CONFLICT DO NOTHING",
                    row["source_id"], row["run_id"], row["id"], meta["crawl"], meta["page_type"],
                    record.url, record.captured_at, sha, len(record.body), record.content_type, cap)
                self.fetched += 1
            wait = max(backoff(row["attempts"]), min(asked or 0.0, 3600.0))
            await c.execute(
                "UPDATE requests SET status=$2::text, http_status=$3, error=$4, lease_until=NULL, "
                "next_attempt_at=now()+make_interval(secs=>$5::float8), "
                "finished_at=CASE WHEN $2::text<>'pending' THEN now() END WHERE id=$1",
                row["id"], "done" if error is None else "pending" if retry else "failed", status, error,
                wait)
            # Common Crawl says 403 as well as 503 when a client is too fast: slow down for good.
            if status in (403, 429, 503):
                await c.execute(
                    "UPDATE host_state SET interval_s=least(interval_s*1.5, 30), "
                    "blocked_until=now()+make_interval(secs=>$2::float8) WHERE host_key=$1", HOST, wait)

    # ---- parse ----

    async def parse_once(self) -> dict[str, int]:
        totals: dict[str, int] = defaultdict(int)
        waiting = await self.pool.fetch(
            "SELECT DISTINCT run_id FROM captures WHERE origin='archive' AND parse_status='pending'")
        for r in waiting:
            for k, v in (await parse.parse_pending(self.pool, r["run_id"], workers=4)).items():
                totals[k] += v
        return totals

    async def parse_loop(self, done: asyncio.Event) -> None:
        while not done.is_set():
            await self.parse_once()
            try:
                await asyncio.wait_for(done.wait(), 5)
            except TimeoutError:
                pass

    async def work(self, blocks: Iterable[list[tuple[int, Page]]]) -> None:
        fetched = asyncio.Event()
        parser = asyncio.create_task(self.parse_loop(fetched))
        try:
            await self.fetch_queue()  # what an earlier start left behind
            for n, block in enumerate(blocks):
                if not self.time_left():
                    break
                added = await self.add(block)
                await self.fetch_queue()
                log.info("block %d: %d requests added, %d records in total", n, added, self.fetched)
        finally:
            fetched.set()
            await parser
            await self.client.aclose()
        await self.parse_once()


async def finalize(pool: asyncpg.Pool) -> int:
    """Rebuild the archive rows of source_snapshots from the captures.

    A day is complete if one capture of that day showed the whole list. As in the live pipeline, a list
    that lost more than 80% of 20 or more jobs since the previous archived copy is not trusted.
    """
    async with pool.acquire() as c, c.transaction():
        await c.execute("DELETE FROM source_snapshots WHERE origin='archive'")
        tag = await c.execute(
            """
            INSERT INTO source_snapshots(source_id, snapshot_date, origin, captured_at, job_count,
                                         complete, run_id)
            WITH cap AS (
              SELECT source_id, (captured_at AT TIME ZONE 'UTC')::date AS day, max(captured_at) AS at,
                     bool_or(coalesce((meta->>'complete')::boolean, false)) AS complete,
                     max(run_id) AS run_id
              FROM captures WHERE origin='archive' AND page_type<>'detail'
                AND parse_status IN ('ok','empty') GROUP BY 1, 2),
            n AS (
              SELECT cap.*, (SELECT count(*) FROM job_snapshots js JOIN jobs j ON j.id=js.job_id
                 WHERE j.source_id=cap.source_id AND js.snapshot_date=cap.day
                   AND js.origin='archive') AS jobs
              FROM cap),
            prev AS (
              SELECT n.*, lag(jobs) OVER (PARTITION BY source_id ORDER BY day) AS before FROM n)
            SELECT source_id, day, 'archive', at, jobs,
                   complete AND NOT (coalesce(before,0) >= $1 AND jobs < before * $2), run_id
            FROM prev
            """, runs.DROP_MIN_JOBS, runs.DROP_RATIO)
    return int(tag.split()[-1])


async def finish_runs(pool: asyncpg.Pool) -> None:
    """Close the runs whose queue is empty. A run with waiting rows stays open for the next start."""
    for r in await pool.fetch(
            "SELECT id FROM runs r WHERE kind='archive' AND status='running' "
            "AND NOT EXISTS (SELECT 1 FROM requests q WHERE q.run_id=r.id AND q.status IN ('pending','leased'))"):
        await runs.finish_run(pool, r["id"])


def rounds(companies: list[tuple[int, list[Page]]]) -> Iterator[list[tuple[int, Page]]]:
    """Blocks of companies; each block is queued as first pages, then second pages and so on.

    That leaves time to parse the first page of a company before its second one is due.
    """
    for i in range(0, len(companies), BLOCK):
        part = companies[i:i + BLOCK]
        for n in range(max(len(pages) for _, pages in part)):
            yield [(sid, pages[n]) for sid, pages in part if n < len(pages)]


# Jobs that disappeared from a complete list while the same title and place came back under another
# id. If the text of one side is unknown, an archived job page may supply it.
NEEDED_DETAILS = """
SELECT DISTINCT s.kind, s.token, j.source_id, j.external_id
FROM repost_candidates rc
CROSS JOIN LATERAL (VALUES (rc.old_job_id), (rc.new_job_id)) v(id)
JOIN jobs j ON j.id=v.id JOIN sources s ON s.id=j.source_id
WHERE j.desc_hash IS NULL
"""


async def detail_pages(pool: asyncpg.Pool) -> list[tuple[int, Page]]:
    rows = await pool.fetch(NEEDED_DETAILS)
    need = {(token_key(r["kind"], r["token"]), r["external_id"]): r["source_id"] for r in rows}
    found: dict[tuple[tuple[str, str], str], Page] = {}
    for p in read_pages():
        key = (token_key(p.kind, p.token), p.external_id)
        if p.page_type != "detail" or p.kind not in DETAIL_KINDS or key not in need:
            continue
        host = urlsplit(p.url).hostname or ""
        if "/embed/" in p.url or host.endswith("api.greenhouse.io"):
            continue
        if key not in found or p.timestamp > found[key].timestamp:
            found[key] = p
    log.info("%d jobs lack a text, %d of them have an archived page", len(need), len(found))
    return [(need[k], p) for k, p in sorted(found.items())]


async def load_sources(pool: asyncpg.Pool) -> dict[tuple[str, str], int]:
    rows = await pool.fetch(
        "SELECT id, kind, token FROM sources WHERE status IN ('active','candidate') "
        "AND kind = ANY($1::text[]) ORDER BY status DESC, id DESC", list(WEIGHTS))
    # Later rows win: an active source before a candidate, then the older one.
    return {token_key(r["kind"], r["token"]): r["id"] for r in rows}


def parse_deadline(value: str) -> datetime:
    """HH:MM in local time; an hour that has passed means tomorrow."""
    now = datetime.now().astimezone()
    hour, minute = map(int, value.split(":"))
    at = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    return (at if at > now else at + timedelta(days=1)).astimezone(UTC)


async def main_async(a: argparse.Namespace) -> dict[str, Any]:
    pool = await create_pool(12)
    if a.finalize:  # one transaction, so it may run beside a loader
        snapshots = await finalize(pool)
        await pool.close()
        return {"archive_snapshots": snapshots}
    guard = await pool.acquire()
    if not await guard.fetchval("SELECT pg_try_advisory_lock($1)", LOCK_ID):
        raise SystemExit("another archive loader is running")
    try:
        loader = Loader(pool, a.deadline, a.max_records, a.crawls)
        for sig in (signal.SIGTERM, signal.SIGINT):
            asyncio.get_running_loop().add_signal_handler(sig, loader.stopping.set)
        log.info("%d leased requests returned to the queue", await loader.open_runs())
        if a.details:
            wanted = [w for w in await detail_pages(pool)
                      if not a.crawls or w[1].crawl in a.crawls]
            blocks: Iterable[list[tuple[int, Page]]] = (
                wanted[i:i + 100] for i in range(0, len(wanted), 100))
        else:
            companies = plan(read_pages(), await load_sources(pool), a.per_company)
            log.info("%d companies have at least %d usable crawls", len(companies), MIN_CRAWLS)
            # The plan is made over all crawls first, so one crawl alone loads exactly the pages
            # that a full load would take from it.
            chosen = [(sid, [p for p in pages if not a.crawls or p.crawl in a.crawls])
                      for sid, pages in companies[:a.companies]]
            blocks = rounds([(sid, pages) for sid, pages in chosen if pages])
        await loader.work(blocks)
        snapshots = await finalize(pool)
        await finish_runs(pool)
        return {"records": loader.fetched, "archive_snapshots": snapshots}
    finally:
        await pool.release(guard)
        await pool.close()


def main() -> None:
    p = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    p.add_argument("--companies", type=int, default=COMPANIES,
                   help="load at most this many companies of the fixed order")
    p.add_argument("--crawls", nargs="*", help="only these crawls, e.g. CC-MAIN-2026-51")
    p.add_argument("--per-company", type=int, default=PER_COMPANY, help="pages per company")
    p.add_argument("--max-records", type=int, help="stop after this many requests")
    p.add_argument("--deadline", type=parse_deadline, help="stop at HH:MM local time")
    p.add_argument("--details", action="store_true", help="load job pages for repost checks")
    p.add_argument("--finalize", action="store_true", help="only rebuild source_snapshots")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    print(json.dumps(asyncio.run(main_async(p.parse_args()))))


if __name__ == "__main__":
    main()
