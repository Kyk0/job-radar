"""The crawler: a durable queue in PostgreSQL, one worker per host, retries and resume.

Life of a request:  pending -> leased -> done | failed | skipped
* A worker leases rows for a few minutes. If the process dies, the lease runs out (or the next
  start gives it back) and the row is tried again.
* The body is saved to disk first. Then "request done" and "capture exists" are committed in one
  transaction, so a crash leaves either both or neither.
* Time slots per host live in the table host_state, so two processes still share one limit.
"""

from __future__ import annotations

import asyncio
import importlib.util
import logging
import random
import sys
import time
import zlib
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

import asyncpg
import httpx

from .. import rawstore
from ..config import settings
from .robots import ROBOTS_MARK, UNREACHABLE_TTL, Robots, RobotsUnreachable

if TYPE_CHECKING:
    from .browser import Browser

log = logging.getLogger("jobradar.crawler")

# httpcore tries `import sniffio` for every new lock and copes when it is missing, but Python does
# not remember a failed import and searches the disk each time. None makes it fail at once.
if "sniffio" not in sys.modules and importlib.util.find_spec("sniffio") is None:
    sys.modules["sniffio"] = None  # type: ignore[assignment]

MAX_ATTEMPTS = 5
SENT_MARK = "jobradar_sent"
ROBOTS_ATTEMPTS = 3
LEASE = timedelta(hours=1)  # a batch on a slow host needs over half an hour; a restart does not wait for it
MAX_BODY = 60_000_000
CLOSE_TIMEOUT = 60
TOTAL_TIMEOUT = 240.0  # the 45 s read timeout restarts with every byte; this one does not
MAX_HOST_WAIT = 3600.0  # a host that asks for a longer break is left alone for the rest of the run
RETRY_STATUS = {408, 425, 429, 500, 502, 503, 504, 520, 521, 522, 523, 524}
BLOCK_STATUS = {401, 403, 451}
CLIENT_POOLS = 16
HOST_ERROR_LIMIT = 15  # so many errors in a row and the host is left alone for a while


def backoff(attempt: int) -> float:
    """2, 8, 32, 128 seconds, with +-50% jitter so that retries do not arrive together."""
    return min(300.0, 2.0 * 4 ** (attempt - 1)) * random.uniform(0.5, 1.5)


def retry_after_seconds(value: str | None) -> float | None:
    """Retry-After is either a number of seconds or an HTTP date."""
    if not value:
        return None
    try:
        return max(0.0, float(value))
    except ValueError:
        pass
    try:
        when = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return max(0.0, (when - datetime.now(UTC)).total_seconds())


class HostPaused(Exception):
    """The host asked for a break that is longer than this run should wait."""


class Crawler:
    def __init__(
        self,
        pool: asyncpg.Pool,
        run_id: int,
        *,
        max_connections: int = 200,
        per_host_inflight: int = 4,
        default_interval: float = 1.0,
        check_robots: bool = True,
        claim_batch: int = 8,
    ) -> None:
        self.pool = pool
        self.run_id = run_id
        self.per_host_inflight = per_host_inflight
        self.default_interval = default_interval
        self.check_robots = check_robots
        self.claim_batch = claim_batch
        self.sem = asyncio.Semaphore(max_connections)
        # httpcore scans its whole pool for every request, which was the largest cost in the load
        # test. Several small pools, with a host always in the same one, make that scan short.
        tls = httpx.create_ssl_context()
        self.clients = [
            httpx.AsyncClient(
                headers={"User-Agent": settings.user_agent, "Accept-Encoding": "gzip, deflate"},
                timeout=httpx.Timeout(45, connect=15, pool=120),
                limits=httpx.Limits(max_connections=max_connections, max_keepalive_connections=20),
                follow_redirects=True, verify=tls,
                event_hooks={"request": [self._check_request]} if check_robots else {},
            )
            for _ in range(CLIENT_POOLS)
        ]
        self.robots = Robots(pool, self.clients[0])
        self.browser: Browser | None = None
        self.stopping = asyncio.Event()

    async def _check_request(self, request: httpx.Request) -> None:
        """Runs before every request, redirects included: a redirect may lead to another host,
        and that host has its own robots.txt. Answers are cached, so this is a dict lookup."""
        if request.extensions.get(ROBOTS_MARK):
            return
        sent = request.extensions.get(SENT_MARK)
        if sent is not None:
            sent["n"] += 1
            if sent["n"] > 1 and self.default_interval > 0:  # a redirect is one more request to a host
                same = request.url.host == sent["host"]
                try:
                    await self._slot(sent["key"] if same else request.url.host)
                except HostPaused as e:
                    raise httpx.ConnectError(str(e), request=request) from e
        try:
            allowed = await self.robots.allowed(str(request.url))
        except RobotsUnreachable as e:
            raise httpx.ConnectError(str(e), request=request) from e
        if not allowed:
            raise ValueError(f"robots.txt of {request.url.host} forbids the redirect target")

    def _client(self, host: str) -> httpx.AsyncClient:
        return self.clients[zlib.crc32(host.encode()) % len(self.clients)]

    async def recover(self) -> int:
        """Give back rows leased by a process that is gone. Only one crawler works on a run."""
        tag = await self.pool.execute(
            # The attempt was never finished or logged, so it does not count against the limit.
            "UPDATE requests SET status='pending', lease_until=NULL, attempts=attempts-1 "
            "WHERE run_id=$1 AND status='leased'",
            self.run_id,
        )
        return int(tag.split()[-1])

    async def run(self) -> None:
        recovered = await self.recover()
        if recovered:
            log.info("resume: %d leased requests returned to the queue", recovered)
        tasks: dict[str, asyncio.Task[None]] = {}
        try:
            while not self.stopping.is_set():
                rawstore.check_disk()
                rows = await self.pool.fetch(
                    "SELECT DISTINCT host_key FROM requests "
                    "WHERE run_id=$1 AND status IN ('pending','leased')",
                    self.run_id,
                )
                tasks = {h: t for h, t in tasks.items() if not t.done()}
                for r in rows:
                    host = r["host_key"]
                    if host not in tasks and len(tasks) < 1500:
                        tasks[host] = asyncio.create_task(self._host_worker(host))
                if not rows:
                    break
                await asyncio.wait(tasks.values(), timeout=5, return_when="FIRST_COMPLETED")
        finally:
            for t in tasks.values():
                t.cancel()
            await asyncio.gather(*tasks.values(), return_exceptions=True)
            for client in self.clients:
                await client.aclose()
            if self.browser:
                try:
                    async with asyncio.timeout(CLOSE_TIMEOUT):
                        await self.browser.close()
                except TimeoutError:
                    log.warning("the browser did not close in %d s, going on without it", CLOSE_TIMEOUT)

    # ---- one host ----

    async def _claim(self, host: str) -> list[asyncpg.Record]:
        return await self.pool.fetch(
            """
            UPDATE requests q SET status='leased', attempts=q.attempts+1, lease_until=now()+$3
            FROM (SELECT id FROM requests
                  WHERE run_id=$1 AND host_key=$2 AND next_attempt_at<=now()
                    AND (status='pending' OR (status='leased' AND lease_until < now()))
                  ORDER BY next_attempt_at, id LIMIT $4 FOR UPDATE SKIP LOCKED) c
            WHERE q.id=c.id
            RETURNING q.id, q.source_id, q.url, q.purpose, q.meta, q.attempts
            """,
            self.run_id, host, LEASE, self.claim_batch,
        )

    async def _slot(self, host: str) -> None:
        """Reserve the next free time slot of this host and wait for it."""
        wait = await self.pool.fetchval(
            """
            INSERT INTO host_state AS h (host_key, interval_s, min_interval_s, next_slot)
            VALUES ($1, $2::float8, $2::float8, clock_timestamp() + make_interval(secs => $2::float8))
            ON CONFLICT (host_key) DO UPDATE SET next_slot =
              greatest(h.next_slot, clock_timestamp(), coalesce(h.blocked_until, '-infinity'))
              + make_interval(secs => h.interval_s)
            RETURNING extract(epoch FROM
              next_slot - make_interval(secs => interval_s) - clock_timestamp())::float8
            """,
            host, self.default_interval,
        )
        if wait and wait > MAX_HOST_WAIT:
            raise HostPaused(f"host asked for a break of {wait:.0f} s")
        if wait and wait > 0:
            await asyncio.sleep(wait)

    async def _host_worker(self, host: str) -> None:
        inflight: set[asyncio.Task[None]] = set()
        try:
            while not self.stopping.is_set():
                batch = await self._claim(host)
                if not batch:
                    if inflight:
                        _, inflight = await asyncio.wait(inflight, return_when="FIRST_COMPLETED")
                        continue
                    delay = await self.pool.fetchval(
                        "SELECT extract(epoch FROM min(greatest(next_attempt_at, lease_until))-now())"
                        "::float8 FROM requests "
                        "WHERE run_id=$1 AND host_key=$2 AND status IN ('pending','leased')",
                        self.run_id, host,
                    )
                    if delay is None:
                        return
                    await asyncio.sleep(min(max(delay, 0.05), 30))
                    continue
                for row in batch:
                    while len(inflight) >= self.per_host_inflight:
                        _, inflight = await asyncio.wait(inflight, return_when="FIRST_COMPLETED")
                    if not await self._ready(row, host):
                        continue
                    inflight.add(asyncio.create_task(self._fetch_safe(row, host)))
            if inflight:
                await asyncio.wait(inflight)
        except asyncio.CancelledError:
            for t in inflight:
                t.cancel()
            raise
        except Exception:
            # A bug or database hiccup on one host must not stop the others: the main loop
            # starts a new worker for this host while it still has work.
            log.exception("worker for %s crashed", host)
            await asyncio.sleep(5)

    async def _ready(self, row: asyncpg.Record, host: str) -> bool:
        """robots.txt and the rate limit. A row that cannot be sent is settled here, so one bad
        URL never stops the worker or the rows behind it."""
        try:
            if self.check_robots and not await self._robots_ok(row, host):
                return False
            if self.default_interval > 0:
                await self._slot(host)
            return True
        except RobotsUnreachable as e:
            await self._not_sent(row, str(e), retry=row["attempts"] < ROBOTS_ATTEMPTS)
        except HostPaused as e:
            await self._not_sent(row, str(e), retry=False)
        except (httpx.InvalidURL, ValueError) as e:
            await self._not_sent(row, f"InvalidURL: {e}"[:300], retry=False)
        return False

    async def _not_sent(self, row: asyncpg.Record, error: str, retry: bool) -> None:
        wait = max(UNREACHABLE_TTL, backoff(row["attempts"]))
        async with self.pool.acquire() as c, c.transaction():
            await self._log_attempt(c, row, datetime.now(UTC), 0, None, 0, error)
            await c.execute(
                "UPDATE requests SET status=$2::text, error=$3, lease_until=NULL, "
                "next_attempt_at=now()+make_interval(secs=>$4::float8), "
                "finished_at=CASE WHEN $2::text='failed' THEN now() END WHERE id=$1",
                row["id"], "pending" if retry else "failed", error, wait,
            )

    async def _robots_ok(self, row: asyncpg.Record, host: str) -> bool:
        if await self.robots.allowed(row["url"], lambda: self._slot(host)):
            delay = await self.robots.crawl_delay(row["url"])
            if delay and delay > self.default_interval:
                await self.pool.execute(
                    "INSERT INTO host_state(host_key, interval_s, min_interval_s) "
                    "VALUES ($1,$2::float8,$2::float8) ON CONFLICT (host_key) DO UPDATE "
                    "SET interval_s=greatest(host_state.interval_s, $2::float8), "
                    "min_interval_s=greatest(host_state.min_interval_s, $2::float8)",
                    host, min(delay, 3600.0),
                )
            return True
        await self.pool.execute(
            "UPDATE requests SET status='skipped', error='robots.txt', attempts=attempts-1, "
            "finished_at=now(), lease_until=NULL WHERE id=$1",
            row["id"],
        )
        return False

    # ---- one request ----

    async def _fetch_safe(self, row: asyncpg.Record, host: str) -> None:
        async with self.sem:
            try:
                await self._fetch(row, host)
            except rawstore.DiskFull:
                self.stopping.set()
            except Exception as e:
                log.exception("request %s failed inside the crawler", row["id"])
                # Without this the row would stay leased and be fetched again without end.
                await self._not_sent(row, f"crawler: {type(e).__name__}", retry=row["attempts"] < MAX_ATTEMPTS)

    async def _fetch(self, row: asyncpg.Record, host: str) -> None:
        started = datetime.now(UTC)
        t0 = time.monotonic()
        status: int | None = None
        body = b""
        error: str | None = None
        broken = False
        headers: httpx.Headers = httpx.Headers()
        final_url = row["url"]
        extra = row["meta"].get("headers") or {}
        try:
            if row["meta"].get("js"):
                status, final_url, body = await self._render(row["url"])
            else:
                async with (
                    asyncio.timeout(TOTAL_TIMEOUT),
                    self._client(host).stream("GET", row["url"], headers=extra, extensions={
                        SENT_MARK: {"n": 0, "key": host, "host": urlsplit(row["url"]).hostname}}) as r,
                ):
                    status, headers, final_url = r.status_code, r.headers, str(r.url)
                    chunks = []
                    size = 0
                    async for chunk in r.aiter_bytes():
                        size += len(chunk)
                        if size > MAX_BODY:
                            raise ValueError("body too large")
                        chunks.append(chunk)
                    body = b"".join(chunks)
        except (httpx.HTTPError, httpx.InvalidURL, TimeoutError, ValueError) as e:
            error = f"{type(e).__name__}: {e}"[:300]
            broken = isinstance(e, (httpx.TransportError, httpx.DecodingError, TimeoutError)
                                ) and not isinstance(e, httpx.UnsupportedProtocol)
        elapsed = int((time.monotonic() - t0) * 1000)
        ok = error is None and status in (200, 206)
        if ok:
            try:
                sha = await rawstore.save_async(body)
            except rawstore.NotText as e:  # a PDF or an image cannot be checked for contact data
                error = str(e)
            else:
                await self._finish_ok(row, started, elapsed, status, body, sha, headers, final_url)
                return
        # A connection that breaks inside a 200 answer is as temporary as one that never opened.
        retry = (status in RETRY_STATUS or broken) and row["attempts"] < MAX_ATTEMPTS
        error = error or f"HTTP {status}"
        wait = backoff(row["attempts"])
        asked = retry_after_seconds(headers.get("retry-after"))
        if asked is not None:
            wait = max(wait, asked)
            retry = retry and wait <= MAX_HOST_WAIT
        async with self.pool.acquire() as c, c.transaction():
            await self._log_attempt(c, row, started, elapsed, status, len(body), error)
            await c.execute(
                "UPDATE requests SET status=$2::text, next_attempt_at=now()+make_interval(secs=>$3::float8), "
                "http_status=$4, error=$5, lease_until=NULL, "
                "finished_at=CASE WHEN $2::text='failed' THEN now() END WHERE id=$1",
                row["id"], "pending" if retry else "failed", wait, status, error,
            )
            await self._host_error(c, host, status, wait if asked is not None else None)

    async def _render(self, url: str) -> tuple[int | None, str, bytes]:
        """Pages of sources with needs_js. The browser starts at the first such page."""
        if self.browser is None:
            from .browser import Browser  # Playwright is only loaded when a source needs it

            self.browser = Browser()
        page = await self.browser.render(url, self.robots.allowed)
        return page.status, page.url, page.body

    async def _finish_ok(
        self, row: asyncpg.Record, started: datetime, elapsed: int, status: int | None,
        body: bytes, sha: str, headers: httpx.Headers, final_url: str,
    ) -> None:
        async with self.pool.acquire() as c, c.transaction():
            await self._log_attempt(c, row, started, elapsed, status, len(body), None)
            await c.execute(
                "UPDATE requests SET status='done', http_status=$2, error=NULL, lease_until=NULL, "
                "finished_at=now() WHERE id=$1",
                row["id"], status,
            )
            if row["source_id"] is not None:
                meta: dict[str, Any] = dict(row["meta"])
                if final_url != row["url"]:
                    meta["final_url"] = final_url
                await c.execute(
                    "INSERT INTO captures(source_id, run_id, request_id, origin, page_type, url, "
                    "captured_at, sha256, bytes, content_type, meta) "
                    "VALUES ($1,$2,$3,'live',$4,$5,$6,$7,$8,$9,$10) ON CONFLICT DO NOTHING",
                    row["source_id"], self.run_id, row["id"], row["purpose"], row["url"], started,
                    sha, len(body), headers.get("content-type"), meta,
                )
            await c.execute(
                # After a slowdown the interval shrinks by 2% per good answer, never below the floor.
                "UPDATE host_state SET consecutive_errors=0, "
                "interval_s=greatest(min_interval_s, interval_s*0.98) "
                "WHERE host_key=(SELECT host_key FROM requests WHERE id=$1) "
                "AND (consecutive_errors>0 OR interval_s>min_interval_s)",
                row["id"],
            )

    @staticmethod
    async def _log_attempt(
        c: Any, row: asyncpg.Record, started: datetime, elapsed: int,
        status: int | None, size: int, error: str | None,
    ) -> None:
        await c.execute(
            "INSERT INTO request_attempts(request_id, attempt, started_at, elapsed_ms, "
            "http_status, bytes, error) VALUES ($1,$2,$3,$4,$5,$6,$7) ON CONFLICT DO NOTHING",
            row["id"], row["attempts"], started, elapsed, status, size, error,
        )

    @staticmethod
    async def _host_error(c: Any, host: str, status: int | None, asked: float | None) -> None:
        """Slow a host down after 429, pause it after many errors in a row. 404 is not an error.
        Several requests may be in flight when the limit hits, so one burst counts once."""
        if status in (404, 410):
            return
        await c.execute(
            """
            INSERT INTO host_state AS h (host_key, consecutive_errors) VALUES ($1, 1)
            ON CONFLICT (host_key) DO UPDATE SET
              consecutive_errors = h.consecutive_errors + 1,
              interval_s = CASE WHEN $2::bool AND coalesce(h.blocked_until, '-infinity') < now()
                THEN least(h.interval_s * 1.5 + 0.1, 30) ELSE h.interval_s END,
              blocked_until = CASE
                WHEN $3::float8 IS NOT NULL THEN now() + make_interval(secs => $3::float8)
                WHEN $2::bool THEN now() + interval '60 seconds'
                WHEN h.consecutive_errors + 1 >= $4 THEN now() + interval '5 minutes'
                ELSE h.blocked_until END
            """,
            host, status == 429, asked, HOST_ERROR_LIMIT,
        )


async def enqueue(pool: asyncpg.Pool, run_id: int, rows: Sequence[dict[str, Any]]) -> int:
    """Add requests to a run. The same URL is added once per run, so this can be repeated."""
    before = await pool.fetchval("SELECT count(*) FROM requests WHERE run_id=$1", run_id)
    await pool.executemany(
        "INSERT INTO requests(run_id, source_id, host_key, url, purpose, meta) "
        "VALUES ($1,$2,$3,$4,$5,$6) ON CONFLICT DO NOTHING",
        [
            (run_id, r["source_id"], r["host_key"], r["url"], r.get("purpose", "listing"),
             r.get("meta", {}))
            for r in rows
        ],
    )
    after = await pool.fetchval("SELECT count(*) FROM requests WHERE run_id=$1", run_id)
    return int(after - before)
