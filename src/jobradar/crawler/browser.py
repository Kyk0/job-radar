"""A real browser for pages that build their job list with JavaScript. Used only when plain HTTP shows
no jobs. Headless Chrome with our honest user agent: no stealth, no cookies kept, no images or media."""

from __future__ import annotations

import asyncio
import os
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

import httpx
from playwright.async_api import Error, Route, async_playwright

from ..config import settings
from .robots import RobotsUnreachable

MAX_PAGES = 4
BLOCKED_TYPES = {"image", "media", "font", "manifest", "texttrack", "websocket", "eventsource", "ping"}
CHROME = os.environ.get("JR_CHROME", "/usr/bin/google-chrome")  # the system browser saves 400 MB of disk
Allowed = Callable[[str], Awaitable[bool]]


class RenderError(httpx.TransportError):
    """The page did not load. A transport error for the crawler, so the usual retries apply."""


@dataclass
class Rendered:
    url: str
    status: int | None
    body: bytes
    hosts: list[str] = field(default_factory=list)


class Browser:
    """async with Browser() as b: await b.render(url). Chrome starts at the first page."""

    def __init__(self, max_pages: int = MAX_PAGES) -> None:
        self.sem = asyncio.Semaphore(max_pages)
        self.lock = asyncio.Lock()
        self.pw: Any = None
        self.browser: Any = None

    async def __aenter__(self) -> Browser:
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.close()

    async def close(self) -> None:
        if self.browser:
            await self.browser.close()
        if self.pw:
            await self.pw.stop()
        self.browser = self.pw = None

    async def _start(self) -> Any:
        async with self.lock:
            if self.browser is None or not self.browser.is_connected():
                self.pw = self.pw or await async_playwright().start()
                self.browser = await self.pw.chromium.launch(
                    executable_path=CHROME, headless=True,
                    args=["--disable-gpu", "--disable-dev-shm-usage", "--disable-extensions"])
        return self.browser

    async def render(self, url: str, allowed: Allowed | None = None) -> Rendered:
        """The page after its scripts ran. `allowed` (robots.txt) is asked about every document and API call."""
        async with self.sem:
            browser = await self._start()
            context = await browser.new_context(
                user_agent=settings.user_agent, service_workers="block", accept_downloads=False)
            hosts: set[str] = set()

            async def gate(route: Route) -> None:
                req = route.request
                try:
                    if req.resource_type in BLOCKED_TYPES:
                        await route.abort()
                        return
                    if req.resource_type in ("document", "xhr", "fetch"):
                        hosts.add(urlsplit(req.url).netloc)
                        if allowed and not await self._ok(allowed, req.url):
                            await route.abort()
                            return
                    await route.continue_()
                except Error:
                    pass  # the page was closed while we decided

            try:
                page = await context.new_page()
                await page.route("**/*", gate)
                response = await page.goto(url, wait_until="domcontentloaded", timeout=30_000)
                try:
                    await page.wait_for_load_state("networkidle", timeout=8_000)
                except Error:
                    pass  # pages with constant background traffic never become idle
                await page.wait_for_timeout(500)
                body = await page.content()
                return Rendered(page.url, response.status if response else None, body.encode("utf-8", "replace"),
                                sorted(hosts))
            except Error as e:
                raise RenderError(str(e).splitlines()[0][:200]) from e
            finally:
                await context.close()

    @staticmethod
    async def _ok(allowed: Allowed, url: str) -> bool:
        try:
            return await allowed(url)
        except RobotsUnreachable:
            return False
