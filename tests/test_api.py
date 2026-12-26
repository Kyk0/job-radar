"""Search API and page against their own database."""

from __future__ import annotations

import re
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest

from jobradar import db
from jobradar.api.app import create_app
from jobradar.api.search import encode_cursor, safe_url, split_terms
from tests.api_db import add_job, database_dsn, fresh_database

NOW = datetime.now(UTC)
EVIL = "<script>alert(1)</script><img src=x onerror=alert(2)>"


@pytest.fixture
async def conn() -> AsyncIterator[Any]:
    async with fresh_database("api") as dsn:
        c = await db.connect(dsn)
        yield c
        await c.close()


@pytest.fixture
async def client(conn: Any) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(database_dsn("api"))
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8090") as c:
            yield c


async def ids(client: httpx.AsyncClient, query: str) -> list[int]:
    reply = await client.get(f"/api/jobs?{query}")
    assert reply.status_code == 200, reply.text
    body = reply.json()
    assert body["total"] == len(body["jobs"]) or body["next_cursor"] or "cursor" in query
    return [j["id"] for j in body["jobs"]]


async def test_filters(client: httpx.AsyncClient, conn: Any) -> None:
    a = await add_job(conn, title="Data Engineer", country="LT", workplace="remote", remote=True,
                      level="senior", skills=["python", "sql"], published_at=NOW - timedelta(days=1))
    b = await add_job(conn, company="Beta_Co", title="Accountant", country="LV", workplace="onsite",
                      remote=False, skills=["excel"], published_at=NOW - timedelta(days=20))
    c = await add_job(conn, title="C++ Developer", country="US", skills=["c++", "python"], published_at=None)
    await add_job(conn, title="Data Engineer", is_open=False)
    assert await ids(client, "") == [a, b, c]  # newest first, no publish date last, closed not shown
    assert await ids(client, "country=LT&country=lv") == [a, b]
    assert await ids(client, "remote=true") == [a]
    assert await ids(client, "remote=false") == [b, c]
    assert await ids(client, "workplace=onsite&workplace=unknown") == [b, c]
    assert await ids(client, "level=senior") == [a]
    assert await ids(client, "level=unknown") == [b, c]
    assert await ids(client, "skills=python&skills=sql") == [a]
    assert await ids(client, "skills=python") == [a, c]
    assert await ids(client, "company=beta_") == [b]
    assert await ids(client, "company=%25") == []  # a literal percent sign, not a wildcard
    assert await ids(client, "posted_within_days=7") == [a]
    assert await ids(client, "q=c%2B%2B") == [c]
    assert len(await ids(client, "include_closed=true")) == 4
    # An HTML form also sends the fields that were left empty.
    assert await ids(client, "q=&company=&posted_within_days=&sort=&country=LT") == [a]


async def test_text_search(client: httpx.AsyncClient, conn: Any) -> None:
    text = await add_job(conn, title="Analyst", description="You will build crawlers for data engineering.")
    title = await add_job(conn, title="Crawler Engineer", published_at=NOW - timedelta(days=9))
    it = await add_job(conn, title="IT Support")
    assert await ids(client, "q=crawler") == [title, text]  # a hit in the title comes first
    assert await ids(client, "q=crawler&sort=date") == [text, title]
    assert await ids(client, "q=crawlers") == [title, text]  # English word forms
    assert await ids(client, "q=analyst+engineering") == [text]  # one word in the title, one in the text
    assert await ids(client, 'q="data+engineering"') == [text]
    assert await ids(client, "q=crawler+-engineer") == []
    assert await ids(client, "q=the+crawler+of+data") == [text]
    assert await ids(client, "q=IT") == [it]
    assert await ids(client, "q=%27%3B+DROP+TABLE+jobs%3B--") == []
    assert await ids(client, "q=%2B%2B%2B") == []
    for odd in ("q=%22", "q=-", "q=%22%22", "q=%00", "q=a%00b", "q=%27%26%7C!():*", "company=%00a"):
        assert (await client.get(f"/api/jobs?{odd}")).status_code == 200


async def test_one_job_per_duplicate_group(client: httpx.AsyncClient, conn: Any) -> None:
    old = await add_job(conn, title="Same", country="LT", dup_group=1, published_at=NOW - timedelta(days=5))
    new = await add_job(conn, title="Same", country="DE", dup_group=1)
    assert await ids(client, "") == [new]
    assert await ids(client, "country=LT") == [old]  # the hidden copy is found when it is the one that fits
    assert await ids(client, "q=same") == [new]
    assert await ids(client, "include_duplicates=true") == [new, old]
    assert [d["id"] for d in (await client.get(f"/api/jobs/{new}")).json()["duplicates"]] == [old]
    facets = (await client.get("/api/facets")).json()
    assert {f["value"]: f["count"] for f in facets["countries"]} == {"DE": 1, "LT": 1}
    stats = (await client.get("/api/stats")).json()
    assert (stats["open_jobs"], stats["open_jobs_without_duplicates"]) == (2, 1)


@pytest.mark.parametrize("extra", ["sort=date", "q=job"])
async def test_pages_have_every_job_once(client: httpx.AsyncClient, conn: Any, extra: str) -> None:
    same_time = NOW - timedelta(days=3)
    want = {await add_job(conn, published_at=None if i % 3 == 0 else same_time) for i in range(11)}
    seen: list[int] = []
    cursor = ""
    for _ in range(10):
        body = (await client.get(f"/api/jobs?limit=2&{extra}{cursor}")).json()
        seen += [j["id"] for j in body["jobs"]]
        if not body["next_cursor"]:
            break
        cursor = "&cursor=" + body["next_cursor"]
    assert len(seen) == 11 and set(seen) == want


async def test_bad_input_is_refused(client: httpx.AsyncClient) -> None:
    for query in ("country=Lithuania", "level=boss", "limit=1000", "posted_within_days=0", "sort=x",
                  "cursor=abc", "cursor=" + encode_cursor([None, "1; DROP TABLE jobs"]),
                  "cursor=" + encode_cursor(["2026-01-01", 1]), "q=" + "a" * 201):
        reply = await client.get(f"/api/jobs?{query}")
        assert (reply.status_code, "error" in reply.json()) == (422, True), query
    assert (await client.get("/?level=boss")).status_code == 422
    assert (await client.get("/api/jobs/999999")).status_code == 404
    assert (await client.get(f"/api/jobs/{2**64}")).status_code == 422


async def test_local_get_only(client: httpx.AsyncClient) -> None:
    assert (await client.get("/healthz")).json() == {"status": "ok"}
    for host in ("evil.example", "127.0.0.1.evil.example", "localhost@evil.example", "0.0.0.0", ""):
        assert (await client.get("/healthz", headers={"Host": host})).status_code == 400, host
    assert (await client.get("/healthz", headers={"Host": "LOCALHOST:1234"})).status_code == 200
    for method in ("POST", "PUT", "DELETE", "HEAD", "OPTIONS"):
        assert (await client.request(method, "/api/jobs")).status_code == 405
    policy = (await client.get("/")).headers["content-security-policy"]
    assert "default-src 'none'" in policy and "unsafe" not in policy


async def test_job_text_is_never_html(client: httpx.AsyncClient, conn: Any) -> None:
    job = await add_job(conn, company=EVIL, title=EVIL, description=EVIL + "\nsecond line", location_raw=EVIL,
                        url="javascript:alert(3)", department=EVIL, employment_type=EVIL)
    await conn.execute("INSERT INTO alerts(job_id, profile, score, reasons) VALUES ($1, 'p', 50, $2)",
                       job, [{"rule": "title", "points": 5, "why": EVIL}])
    await add_job(conn, title="Good link")
    for path in ("/", "/?q=" + EVIL.replace("<", "%3C").replace(" ", "+"), f"/jobs/{job}",
                 f"/jobs/{job}?pane=true"):
        page = (await client.get(path)).text
        assert "&lt;script&gt;" in page
        assert "<script>" not in page and "<img" not in page and "javascript:" not in page, path
    page = (await client.get("/")).text
    links = re.findall(r'<a [^>]*href="http[^>]*>', page)
    assert links and all('rel="noopener noreferrer"' in x for x in links)
    assert not re.findall(r'<(?:script|link|img)[^>]*(?:src|href)="(?!/static/)', page)  # no CDN


def test_helpers() -> None:
    assert safe_url("https://a.example/x") == "https://a.example/x"
    for bad in ("javascript:alert(1)", "data:text/html,x", "//a.example", "ftp://a.example", "http://[",
                "", None):
        assert safe_url(bad) is None
    assert split_terms('"data engineer" python -java - ""') == [
        (True, '"data engineer"'), (True, "python"), (False, "java")]
