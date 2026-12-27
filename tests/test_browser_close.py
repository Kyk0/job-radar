"""A crawl with a real browser must end. Run 46 did not: forked parse workers held the browser helper's pipe."""

from __future__ import annotations

import asyncio
import os
from typing import Any

import pytest

from jobradar.crawler import browser
from jobradar.pipeline import parse, runs

from .test_career_flow import URL, answer, make_source


WAITING = "SELECT count(*) FROM captures WHERE parse_status='pending'"


@pytest.mark.skipif(not os.path.exists(browser.CHROME), reason="needs Chrome")
async def test_browser_closes_while_parse_workers_live(pool: Any) -> None:
    run_id = await runs.get_run(pool, "live", "live:browser")
    await make_source(pool)
    await runs.enqueue_live(pool, run_id, None, None)
    await answer(pool, run_id, URL, "<p>x</p>")
    await pool.execute("UPDATE captures SET parse_status='pending'")
    b, stop = browser.Browser(), asyncio.Event()
    await b._start()
    parser = asyncio.create_task(parse.parse_pending(pool, run_id, workers=1, stop=stop))
    try:
        while await pool.fetchval("SELECT count(*) FROM captures WHERE parse_status='pending'"):
            await asyncio.sleep(0.1)
        await asyncio.wait_for(b.close(), 20)
    finally:
        stop.set()
        await parser
