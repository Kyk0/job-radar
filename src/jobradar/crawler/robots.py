"""robots.txt: fetched once a day per host, kept in the database, obeyed for every request."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from urllib.parse import urlsplit

import asyncpg
import httpx
from protego import Protego

from ..config import settings

Wait = Callable[[], Awaitable[None]]


class Robots:
    def __init__(self, pool: asyncpg.Pool, client: httpx.AsyncClient) -> None:
        self.pool = pool
        self.client = client
        self.cache: dict[str, tuple[Protego | None, bool]] = {}
        self.locks: dict[str, asyncio.Lock] = {}

    async def _load(self, host: str, wait: Wait | None) -> tuple[Protego | None, bool]:
        row = await self.pool.fetchrow(
            "SELECT http_status, body FROM robots "
            "WHERE host=$1 AND fetched_at > now() - interval '24 hours'",
            host,
        )
        if row is None:
            status: int | None = None
            body = ""
            if wait:  # robots.txt counts against the host's rate limit like any other request
                await wait()
            try:
                r = await self.client.get(host + "/robots.txt", follow_redirects=True)
                status = r.status_code
                body = r.text[:500_000].replace("\x00", "") if r.status_code == 200 else ""
            except httpx.HTTPError:
                pass
            rules = Protego.parse(body)
            await self.pool.execute(
                "INSERT INTO robots(host, fetched_at, http_status, body, crawl_delay) "
                "VALUES ($1, now(), $2, $3, $4) ON CONFLICT (host) DO UPDATE SET "
                "fetched_at=now(), http_status=$2, body=$3, crawl_delay=$4",
                host, status, body, rules.crawl_delay(settings.user_agent),
            )
        else:
            status, body = row["http_status"], row["body"] or ""
        # RFC 9309: 4xx means "no rules", 5xx or no answer means "do not crawl".
        reachable = status is not None and status < 500
        return Protego.parse(body), reachable

    async def _get(self, url: str, wait: Wait | None = None) -> tuple[Protego | None, bool]:
        parts = urlsplit(url)
        host = f"{parts.scheme}://{parts.netloc}"
        async with self.locks.setdefault(host, asyncio.Lock()):
            if host not in self.cache:
                self.cache[host] = await self._load(host, wait)
        return self.cache[host]

    async def allowed(self, url: str, wait: Wait | None = None) -> bool:
        rules, reachable = await self._get(url, wait)
        return reachable and (rules is None or rules.can_fetch(url, settings.user_agent))

    async def crawl_delay(self, url: str) -> float | None:
        rules, _ = await self._get(url)
        return rules.crawl_delay(settings.user_agent) if rules else None
