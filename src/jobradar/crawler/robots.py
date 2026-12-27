"""robots.txt: fetched once a day per host, kept in the database, obeyed for every request."""

from __future__ import annotations

import asyncio
import re
import time
from collections.abc import Awaitable, Callable
from urllib.parse import urlsplit

import asyncpg
import httpx
from protego import Protego

from ..config import settings

Wait = Callable[[], Awaitable[None]]
ROBOTS_MARK = "jobradar_robots"
UNREACHABLE_TTL = 60.0  # seconds before a robots.txt that gave no usable answer is asked for again


class RobotsUnreachable(Exception):
    """No answer, 429 or 5xx. RFC 9309: do not crawl now. It is an outage, not a refusal, so the
    caller tries again later instead of dropping the site."""


def usable(status: int | None) -> bool:
    return status is not None and status < 500 and status != 429


_ADDRESS = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)*\.[a-z]{2,}", re.I)  # "Disallow: /@user/" is a rule and stays


def only_rules(body: str) -> str:
    """The lines a crawler reads. Comments go, because they often hold a name and an address.
    Some hosts answer with a web page, so lines with tags and contact lines go too."""
    lines = (line.split("#", 1)[0].strip() for line in body.lstrip("\ufeff").splitlines())
    return "\n".join(line for line in lines
                     if re.match(r"[A-Za-z][A-Za-z -]{2,24}:", line) and not _ADDRESS.search(line)
                     and not re.search(r"<\w|tel:|^(?:tel|phone|fax|mobil|e-?mail)", line, re.I))


class Robots:
    def __init__(self, pool: asyncpg.Pool, client: httpx.AsyncClient) -> None:
        self.pool = pool
        self.client = client
        self.cache: dict[str, Protego] = {}
        self.down: dict[str, float] = {}
        self.locks: dict[str, asyncio.Lock] = {}

    async def _load(self, host: str, wait: Wait | None) -> Protego:
        row = await self.pool.fetchrow(
            "SELECT http_status, body FROM robots "
            "WHERE host=$1 AND fetched_at > now() - interval '24 hours'",
            host,
        )
        if row is None or not usable(row["http_status"]):
            status: int | None = None
            body = ""
            if wait:  # robots.txt counts against the host's rate limit like any other request
                await wait()
            try:
                # The mark goes along with redirects, so the crawler's request hook does not ask for
                # the rules of this host while they are being loaded: it would wait for itself.
                r = await self.client.get(host + "/robots.txt", follow_redirects=True,
                                          extensions={ROBOTS_MARK: True})
                status = r.status_code
                body = r.text[:500_000].replace("\x00", "") if r.status_code == 200 else ""
            except httpx.HTTPError:
                pass
            rules = Protego.parse(body)
            await self.pool.execute(
                "INSERT INTO robots(host, fetched_at, http_status, body, crawl_delay) "
                "VALUES ($1, now(), $2, $3, $4) ON CONFLICT (host) DO UPDATE SET "
                "fetched_at=now(), http_status=$2, body=$3, crawl_delay=$4",
                host, status, only_rules(body), rules.crawl_delay(settings.user_agent),
            )
        else:
            status, body = row["http_status"], row["body"] or ""
        if not usable(status):
            raise RobotsUnreachable(f"robots.txt: {f'HTTP {status}' if status else 'no answer'}")
        return Protego.parse(body)  # RFC 9309: any other 4xx means "no rules"; its body is empty here

    async def _get(self, url: str, wait: Wait | None = None) -> Protego:
        parts = urlsplit(url)
        host = f"{parts.scheme}://{parts.netloc}"
        async with self.locks.setdefault(host, asyncio.Lock()):
            if host not in self.cache:
                if time.monotonic() < self.down.get(host, 0):
                    raise RobotsUnreachable("robots.txt: no usable answer a moment ago")
                try:
                    self.cache[host] = await self._load(host, wait)
                except RobotsUnreachable:
                    self.down[host] = time.monotonic() + UNREACHABLE_TTL
                    raise
        return self.cache[host]

    async def allowed(self, url: str, wait: Wait | None = None) -> bool:
        return (await self._get(url, wait)).can_fetch(url, settings.user_agent)

    async def crawl_delay(self, url: str) -> float | None:
        return (await self._get(url)).crawl_delay(settings.user_agent)
