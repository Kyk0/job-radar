"""Career pages in the pipeline: which job pages are fetched, the browser flag, and no foreign adverts."""

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from jobradar import rawstore
from jobradar.crawler import browser as browser_module
from jobradar.crawler.engine import Crawler
from jobradar.discovery.register import mark_partial
from jobradar.parser_agent.evaluate import SavedPage, evaluate
from jobradar.pipeline import parse, runs

from .conftest import add_source
from .test_parser_agent import GOOD

LISTING = """<a href="/jobs/1">Cook</a><a href="/jobs/2">Driver</a><a href="?page=2">2</a>
<a href="https://board.example/jobs/3">Welder</a>"""
DETAIL = '<script type="application/ld+json">{"@type":"JobPosting","title":"Cook","description":"Cook food"}</script>'
URL = "https://acme.lt/jobs"


async def make_source(pool: Any, needs_js: bool = False) -> int:
    sid = await add_source(pool, "career_page", URL, host_key="acme.lt")
    await pool.execute("UPDATE sources SET parser='jsonld', status='active', needs_js=$2, config=$3 WHERE id=$1", sid,
                       needs_js, {"start_urls": [URL], "meta": {"link_re": r"https://[^/]+/jobs/\d+"}})
    return sid


async def answer(pool: Any, run_id: int, url: str, body: str) -> None:
    """Store a response as the crawler would and parse it."""
    q = await pool.fetchrow("UPDATE requests SET status='done' WHERE run_id=$1 AND url=$2 RETURNING *", run_id, url)
    await pool.execute(
        "INSERT INTO captures(source_id, run_id, request_id, origin, page_type, url, captured_at, sha256, bytes, meta) "
        "VALUES ($1,$2,$3,'live',$4,$5,$6,$7,1,$8)", q["source_id"], run_id, q["id"], q["purpose"], url,
        datetime.now(UTC), rawstore.save(body.encode()), q["meta"])
    await parse.parse_pending(pool, run_id, workers=1)


async def test_job_pages_are_fetched_only_until_they_give_a_description(pool: Any) -> None:
    sid = await make_source(pool, needs_js=True)
    first = await runs.get_run(pool, "live", "live:1")
    await runs.enqueue_live(pool, first)
    await answer(pool, first, URL, LISTING)
    rows = await pool.fetch("SELECT url, purpose, meta FROM requests WHERE run_id=$1 ORDER BY id", first)
    assert [(r["url"], r["purpose"]) for r in rows] == [
        (URL, "listing"), (URL + "?page=2", "page"), (URL + "/1", "detail"), (URL + "/2", "detail")]
    assert all(r["meta"]["js"] and r["meta"]["link_re"] for r in rows), "every page keeps the source's flags"
    await answer(pool, first, URL + "/1", DETAIL)
    jobs = await pool.fetch(
        "SELECT external_id, title, description, country FROM jobs WHERE source_id=$1 ORDER BY 1", sid)
    assert [tuple(j) for j in jobs] == [("/jobs/1", "Cook", "Cook food", "LT"), ("/jobs/2", "Driver", None, "LT")]

    second = await runs.get_run(pool, "live", "live:2")
    await runs.enqueue_live(pool, second)
    await answer(pool, second, URL, LISTING)
    details = await pool.fetch("SELECT url FROM requests WHERE run_id=$1 AND purpose='detail'", second)
    assert [r["url"] for r in details] == [URL + "/2"]
    assert await pool.fetchval("SELECT description FROM jobs WHERE external_id='/jobs/1'") == "Cook food"


async def test_partial_lists_never_count_as_complete(pool: Any) -> None:
    sid = await make_source(pool)
    await pool.execute(
        "INSERT INTO career_checks(company_id, outcome, sitemap_jobs) SELECT company_id, 'candidate', $2 FROM sources "
        "WHERE id=$1", sid, [f"{URL}/{i}" for i in range(50)])
    run = await runs.get_run(pool, "live", "live:1")
    await runs.enqueue_live(pool, run)
    await answer(pool, run, URL, LISTING)
    assert await mark_partial(pool) == 1
    assert not await pool.fetchval("SELECT (meta->>'complete')::bool FROM captures")
    again = await runs.get_run(pool, "live", "live:2")
    await runs.enqueue_live(pool, again)
    await answer(pool, again, URL, LISTING)
    assert not await pool.fetchval("SELECT (meta->>'complete')::bool FROM captures WHERE run_id=$1", again)


async def test_crawler_uses_the_browser_only_when_asked(pool: Any, monkeypatch: Any) -> None:
    await make_source(pool, needs_js=True)
    seen = []

    class Fake:
        async def render(self, url: str, allowed: Any) -> browser_module.Rendered:
            seen.append(url)
            return browser_module.Rendered(url, 200, LISTING.encode())

        async def close(self) -> None:
            pass

    monkeypatch.setattr(browser_module, "Browser", Fake)
    run = await runs.get_run(pool, "live", "live:1")
    await runs.enqueue_live(pool, run)
    await Crawler(pool, run, check_robots=False, default_interval=0).run()
    assert seen == [URL]
    assert await pool.fetchval("SELECT status FROM requests WHERE run_id=$1", run) == "done"


def test_repair_page_may_be_empty_or_no_longer_requested(tmp_path: Path) -> None:
    (tmp_path / "l.html").write_text('<ul class="jobs"><li><a href="/job/1">Cook</a></li></ul>')
    (tmp_path / "d.html").write_text(f"<h1>Cook</h1><article>{'Cook food every day. ' * 20}</article>")
    (tmp_path / "bad.html").write_text("<p>other language</p>")
    when = "2026-12-25T00:00:00+00:00"
    pages = [SavedPage(str(tmp_path / "l.html"), "https://a.example/jobs", "listing", "t", when),
             SavedPage(str(tmp_path / "d.html"), "https://a.example/job/1", "detail", "t", when),
             SavedPage(str(tmp_path / "bad.html"), "https://a.example/fr", "page", "t", when, {"repair": True})]
    scored = {p.url for p in pages}
    good = tmp_path / "parser.py"
    good.write_text(GOOD)
    assert evaluate(good, pages, scored, set(), []).ok
    good.write_text(GOOD.replace('for j in jobs])', 'for j in jobs] + [("https://a.example/fr", "page")])'))
    assert evaluate(good, pages, scored, set(), []).categories == ["exception"]
