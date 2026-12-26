"""Command line: `jobradar <command>`. The Airflow DAG calls the same commands."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import signal
from collections.abc import Callable
from typing import Any

from . import db
from .crawler.engine import Crawler
from .discovery.load import load_candidates
from .pipeline import parse, runs


async def cmd_migrate(a: argparse.Namespace) -> Any:
    return await db.migrate()


async def cmd_discover(a: argparse.Namespace) -> Any:
    pool = await db.create_pool(4)
    return {"new_sources": await load_candidates(pool, allowed=set(a.kinds or []) or None)}


def _stopper(crawler: Crawler) -> Callable[[asyncio.Task[Any]], None]:
    def stop(task: asyncio.Task[Any]) -> None:
        if not task.cancelled():
            crawler.stopping.set()

    return stop


async def cmd_fetch(a: argparse.Namespace) -> Any:
    """Crawl and parse at the same time, so pagination links found by parsers are followed."""
    pool = await db.create_pool(40)
    stop_all, budget_over = asyncio.Event(), asyncio.Event()
    run_id = await runs.get_run(pool, "live", a.run_key or runs.today_key())
    if not a.resume_only:
        added = await runs.enqueue_live(pool, run_id, a.limit, a.kinds)
        logging.info("run %d: %d requests added", run_id, added)
    # One crawler per run. A second one (say, Airflow while a manual run is active) waits here
    # and then finds the work already done.
    lock = await pool.acquire()
    await lock.execute("SELECT pg_advisory_lock(727002, $1::int)", run_id, timeout=86400)
    totals: dict[str, int] = {"jobs": 0}
    deadline = asyncio.get_running_loop().call_later(
        a.max_hours * 3600, budget_over.set) if a.max_hours else None
    for sig in (signal.SIGTERM, signal.SIGINT):
        asyncio.get_running_loop().add_signal_handler(sig, stop_all.set)
    while not stop_all.is_set() and not budget_over.is_set():
        crawler = Crawler(pool, run_id)
        fetched = asyncio.Event()
        parser = asyncio.create_task(parse.parse_pending(pool, run_id, a.workers, stop=fetched))
        watchers = [asyncio.create_task(e.wait()) for e in (stop_all, budget_over)]
        for w in watchers:
            w.add_done_callback(_stopper(crawler))
        try:
            await crawler.run()
        finally:
            for w in watchers:
                w.cancel()
            fetched.set()
            for k, v in (await parser).items():
                totals[k] = totals.get(k, 0) + v
        left = await pool.fetchval(
            "SELECT count(*) FROM requests WHERE run_id=$1 AND status IN ('pending','leased')",
            run_id)
        if not left or crawler.stopping.is_set():
            break
    if deadline:
        deadline.cancel()
    if budget_over.is_set() and not stop_all.is_set():
        totals["out_of_time"] = await runs.skip_rest(pool, run_id)
    await lock.execute("SELECT pg_advisory_unlock_all()")
    await pool.release(lock)
    await pool.close()
    if stop_all.is_set():
        # Not finished: Airflow must see a failure, or it would go on to close "missing" jobs.
        raise SystemExit("stopped before the queue was empty; start again to resume")
    return {"run_id": run_id, "left": left, **totals}


async def cmd_parse(a: argparse.Namespace) -> Any:
    pool = await db.create_pool(20)
    if a.reparse:
        await pool.execute("UPDATE captures SET parse_status='pending' WHERE source_id IN "
                           "(SELECT id FROM sources WHERE kind=$1 AND status<>'disabled')", a.reparse)
    return await parse.parse_pending(pool, workers=a.workers)


async def cmd_finalize(a: argparse.Namespace) -> Any:
    pool = await db.create_pool(4)
    run_id = await runs.get_run(pool, "live", a.run_key or runs.today_key())
    out = await runs.finalize_sources(pool, run_id)
    return await runs.finish_run(pool, run_id, out)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    p = argparse.ArgumentParser(prog="jobradar")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("migrate").set_defaults(fn=cmd_migrate)
    s = sub.add_parser("discover")
    s.add_argument("--kinds", nargs="*")
    s.set_defaults(fn=cmd_discover)
    s = sub.add_parser("fetch")
    s.add_argument("--run-key")
    s.add_argument("--limit", type=int)
    s.add_argument("--kinds", nargs="*")
    s.add_argument("--workers", type=int)
    s.add_argument("--resume-only", action="store_true")
    s.add_argument("--max-hours", type=float, help="leave the rest to the next run after this")
    s.set_defaults(fn=cmd_fetch)
    s = sub.add_parser("parse")
    s.add_argument("--reparse", help="parse all captures of this source kind again")
    s.add_argument("--workers", type=int)
    s.set_defaults(fn=cmd_parse)
    s = sub.add_parser("finalize")
    s.add_argument("--run-key")
    s.set_defaults(fn=cmd_finalize)
    a = p.parse_args()
    print(json.dumps(asyncio.run(a.fn(a)), default=str))


if __name__ == "__main__":
    main()
