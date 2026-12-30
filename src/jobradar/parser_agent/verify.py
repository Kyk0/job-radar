"""Test the parsers that are in use now on pages their author never had, and keep the evidence.

Two checks per active career page source, both with the rules of evaluate.py:
  holdout  the saved pages that were held back when the parser was written;
  live     job pages the daily crawl fetched later that are not among the saved pages at all.

A page counts as unseen only if its bytes (SHA-256), its text and its URL are all absent from every page
given to the agent, in any attempt for the site. The split into train and holdout is a pure function of
the saved pages, so it is computed again here. Its rule changed once: attempts before harness 3 did not
put pages that look like jobs first. A site with attempts under both rules counts both splits as seen.
Attempts from 26 December on also store the hashes when they run.

    python -m jobradar.parser_agent.verify             # saved pages only, no requests
    python -m jobradar.parser_agent.verify --js        # sites that need Playwright: open the list and 2 new jobs
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import logging
import shutil
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import asyncpg

from .. import db, rawstore
from ..config import ROOT, VAR
from ..crawler.browser import Browser
from ..discovery.career_pages import SiteClient
from ..parsers import jsonld
from ..parsers.jsonld import canonical_url
from ..parsers.registry import SITES
from ..pipeline.runs import finish_run, get_run
from ..text import html_to_text
from .evaluate import Report, SavedPage, evaluate, looks_like_job, run_parser
from .run import menu, split

log = logging.getLogger("jobradar.verify")
MAX_LIVE = 10  # job pages per site
WHEN = "2026-12-26T00:00:00+00:00"


def file_hash(path: Path) -> str | None:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else None


def text_hash(body: bytes) -> str:
    return hashlib.sha256(html_to_text(body.decode("utf-8", "replace")).encode()).hexdigest()


def seen_by_agent(pages: list[dict[str, Any]], rules: set[str]) -> list[dict[str, Any]]:
    """Every page that was in a sandbox, under each split rule that the site had attempts with."""
    train = []
    if "new" in rules:
        train += split([p | {"likely": looks_like_job(p["url"], rawstore.load(p["sha"]))} if p["type"] == "detail"
                        else p for p in pages])[0]
    if "old" in rules:
        train += split(pages)[0]
    return list({p["sha"]: p for p in train}.values())


class Seen:
    def __init__(self, pages: list[dict[str, Any]]) -> None:
        self.hashes = {p["sha"] for p in pages}
        self.texts = {text_hash(rawstore.load(p["sha"])) for p in pages}
        self.urls = {canonical_url(p["url"]) for p in pages}

    def has(self, p: dict[str, Any]) -> bool:
        return (p["sha"] in self.hashes or canonical_url(p["url"]) in self.urls
                or text_hash(rawstore.load(p["sha"])) in self.texts)


def judge(parser: Path, folder: Path, listing: str, pages: list[dict[str, Any]], test: list[dict[str, Any]],
          nav: set[str], sitemap: list[str], meta: dict[str, Any]) -> Report:
    """Listing pages from `pages` only say which jobs the site lists; the verdict is about `test`."""
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True)
    saved = []
    for i, p in enumerate(pages):
        path = folder / f"{p['type']}_{i}.html"
        path.write_bytes(rawstore.load(p["sha"]))
        extra = {"repair": True} if p.get("repair") else {}
        saved.append(SavedPage(str(path), canonical_url(p["url"]), p["type"], listing, WHEN, meta | extra))
    try:
        return evaluate(parser, saved, {canonical_url(p["url"]) for p in test}, nav, sitemap)
    finally:
        shutil.rmtree(folder, ignore_errors=True)


async def open_with_browser(client: SiteClient, row: asyncpg.Record, parser: Path, meta: dict[str, Any],
                            ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], int]:
    """(list page, up to 2 job pages that were never saved before, number of jobs on the list) as of now."""
    page = await client.get(row["listing_url"], "career_listing", js=True)
    if not page.ok:
        log.info("%s: list page not readable: %s %s", row["site"], page.status, page.error)
        return [], [], 0
    lists = [{"url": row["listing_url"], "sha": page.sha, "type": "listing"}]
    folder = VAR / "parser_agent" / "verify"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{row['site']}.html"
    path.write_bytes(page.body)
    saved = SavedPage(str(path), canonical_url(row["listing_url"]), "listing", row["listing_url"], WHEN, meta)
    result = (await asyncio.to_thread(run_parser, parser, [saved]))[0]
    path.unlink()
    if "error" in result:
        log.info("%s: %s", row["site"], result["error"])
        return lists, [], 0
    known = {canonical_url(p["url"]) for p in row["pages"]}
    details = []
    for job in [j for j in result["jobs"] if canonical_url(j["url"]) not in known][:2]:
        d = await client.get(job["url"], "career_detail", js=True)
        if d.ok:
            details.append({"url": job["url"], "sha": d.sha, "type": "detail"})
    return lists, details, len(result["jobs"])


async def check(pool: asyncpg.Pool, row: asyncpg.Record, client: SiteClient | None = None) -> str:
    slug, name = row["site"], row["parser"].removeprefix("site:")
    own = row["parser"].startswith("site:")
    parser = SITES / f"{name}.py" if own else Path(jsonld.__file__)
    accepted = await pool.fetchrow(
        "SELECT attempt, code_path FROM parser_attempts WHERE site=$1 AND status='accepted' AND (attempt>0)=$2 "
        "ORDER BY attempt DESC LIMIT 1", name if own else slug, own)
    rules = {r["rule"] for r in await pool.fetch(
        "SELECT DISTINCT CASE WHEN agent !~ 'harness' OR agent ~ 'harness 2$' THEN 'old' ELSE 'new' END AS rule "
        "FROM parser_attempts WHERE site=$1 AND attempt>0", name)}
    shown = await asyncio.to_thread(seen_by_agent, row["pages"], rules) if own else []
    seen = await asyncio.to_thread(Seen, shown)
    meta = {"link_re": row["link_re"]} if not own else {}
    nav = await menu(pool, row)
    held = [p for p in row["pages"]
            if p["type"] != "listing" and not p.get("repair") and p["sha"] not in seen.hashes]
    live = [dict(r) for r in await pool.fetch(
        "SELECT DISTINCT ON (url) url, sha256 AS sha, page_type AS type FROM captures WHERE source_id=$1 "
        "AND origin='live' AND page_type='detail' ORDER BY url, id", row["source_id"])]
    lists = [dict(r) for r in await pool.fetch(
        "SELECT DISTINCT ON (url) url, sha256 AS sha, page_type AS type FROM captures WHERE source_id=$1 "
        "AND origin='live' AND page_type<>'detail' AND parse_status='ok' ORDER BY url, id DESC", row["source_id"])]
    listed = None
    if client:
        lists, live, listed = await open_with_browser(client, row, parser, meta)
    known = await asyncio.to_thread(Seen, row["pages"])
    outcome = []
    for kind, candidates in (("holdout", held), ("live", live)):
        # A live page must be new against all saved pages, not only against the training pages.
        test = [p for p in candidates if not (known if kind == "live" else seen).has(p)]
        left_out = len(candidates) - len(test)
        if kind == "live":
            test = sorted(test, key=lambda p: p["sha"])[:MAX_LIVE]
        around = row["pages"] if kind == "holdout" else lists + test
        report = None
        if any(p["type"] == "detail" for p in test):
            report = await asyncio.to_thread(
                judge, parser, VAR / "parser_agent" / "verify" / f"{slug}_{kind}", row["listing_url"], around, test,
                nav, row["sitemap_jobs"], meta)
            # The daily crawl may have gone on: a job page whose list page was not fetched cannot be matched.
            if kind == "live" and not report.numbers["details_checked"]:
                report = None
        ok = report.ok if report else None
        result = report.numbers | {"messages": report.messages[:8]} if report else None
        if kind == "live" and listed is not None:
            result = (result or {}) | {"listed_with_playwright": listed}
        await pool.execute(
            "INSERT INTO parser_checks(site, kind, source_id, parser, parser_sha256, accepted_attempt, "
            "accepted_sha256, train_hashes, test_hashes, left_out, ok, result) "
            "VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12) "
            "ON CONFLICT (site, kind) DO UPDATE SET source_id=$3, checked_at=now(), parser=$4, parser_sha256=$5, "
            "accepted_attempt=$6, accepted_sha256=$7, train_hashes=$8, test_hashes=$9, left_out=$10, ok=$11, "
            "result=$12",
            slug, kind, row["source_id"], row["parser"], file_hash(parser), accepted and accepted["attempt"],
            file_hash(ROOT / accepted["code_path"]) if accepted else None, sorted(seen.hashes),
            [p["sha"] for p in test], left_out, ok, result)
        outcome.append(f"{kind} {ok}")
    if listed is not None:
        log.info("%s: %d jobs listed now, %s", slug, listed, outcome[-1])
    return ("agent " if own else "generic ") + ", ".join(outcome)


async def run(js: bool = False) -> Counter[str]:
    pool = await db.create_pool(4)
    rows = await pool.fetch(
        "SELECT k.*, s.id AS source_id, s.parser, c.website FROM sources s JOIN career_checks k USING (company_id) "
        "JOIN companies c ON c.id=s.company_id WHERE s.kind='career_page' AND s.status='active' "
        # Without --js the result of an earlier look with the browser stays.
        "AND CASE WHEN $1 THEN s.needs_js ELSE NOT s.needs_js OR NOT EXISTS "
        "(SELECT 1 FROM parser_checks c WHERE c.source_id=s.id) END ORDER BY k.site", js)
    counts: Counter[str] = Counter()
    sem = asyncio.Semaphore(6)
    client: SiteClient | None = None

    async def one(row: asyncpg.Record) -> None:
        async with sem:
            result = await check(pool, row, client)
            counts[result] += 1
            if "False" in result or "None" in result:
                log.info("%s: %s", row["site"], result)

    if js:
        run_id = await get_run(pool, "validate", f"validate:playwright:{datetime.now(UTC).date()}")
        async with Browser() as browser:
            client = SiteClient(pool, run_id, browser)
            await asyncio.gather(*(one(r) for r in rows))
            await client.http.aclose()
        await finish_run(pool, run_id)
    else:
        await asyncio.gather(*(one(r) for r in rows))
    await pool.execute("DELETE FROM parser_checks p USING sources s WHERE s.id=p.source_id AND s.status<>'active'")
    await pool.close()
    return counts


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    cli = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    cli.add_argument("--js", action="store_true")
    args = cli.parse_args()
    for key, n in sorted(asyncio.run(run(args.js)).items()):
        print(n, key)
