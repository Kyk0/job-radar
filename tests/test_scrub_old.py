"""Old raw files and texts are cleaned in place, and every reference follows."""

# ruff: noqa: E501
from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import zstandard

from jobradar import rawstore
from jobradar.pipeline import scrub_old

from .conftest import add_source


def save_old(body: bytes) -> str:
    """As the first version of rawstore did: no cleaning."""
    sha = hashlib.sha256(body).hexdigest()
    path = rawstore.raw_path(sha)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(zstandard.ZstdCompressor().compress(body))
    return sha


async def test_old_data_is_cleaned(pool: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rawstore, "RAW", tmp_path / "raw")
    monkeypatch.setattr(scrub_old, "VAR", tmp_path)
    monkeypatch.setattr(scrub_old, "YOUNG", -5.0)
    page = tmp_path / "parser_agent" / "pages" / "x" / "train_detail_0.html"
    page.parent.mkdir(parents=True)
    page.write_text("<p>Contact: Jane Doe, jane@example.com</p>")
    source = await add_source(pool)
    dirty = save_old(b"<p>Contact: Jane Doe, jane@example.com</p>")
    waiting = save_old(b"<p>Contact: Jane Doe, jane.doe@example.com</p>")
    clean = save_old(b"<p>We build pipelines</p>")
    pdf = save_old(b"%PDF-1.7 x")
    for sha, status in ((dirty, "ok"), (waiting, "pending"), (clean, "ok")):
        await pool.execute("INSERT INTO captures(source_id, origin, page_type, url, captured_at, sha256, bytes, parse_status) "
                           "VALUES ($1,'live','feed','http://x',now(),$2,1,$3)", source, sha, status)
    company = await pool.fetchval("SELECT company_id FROM sources WHERE id=$1", source)
    await pool.execute("INSERT INTO career_checks(company_id, site, outcome, pages) VALUES ($1,'x','ok',$2)",
                       company, [{"sha": dirty, "url": "http://x"}])
    run = await pool.fetchval("INSERT INTO runs(kind, run_key) VALUES ('live', 't') RETURNING id")
    await pool.execute("INSERT INTO requests(run_id, source_id, host_key, url, purpose, meta) "
                       "SELECT $3, $1, 'x', 'http://x/a.pdf', 'career_page', $2", source, {"sha": pdf}, run)
    await pool.execute("INSERT INTO parser_checks(site, kind, source_id, parser, train_hashes, test_hashes, left_out) "
                       "VALUES ('x','holdout',$1,'site:x',$2,$3,0)", source, [dirty], [clean])
    job = await pool.fetchval(
        "INSERT INTO jobs(source_id, external_id, url, title, title_norm, description, desc_hash, first_seen_at, last_seen_at) "
        "VALUES ($1,'1','http://x/1','Cook','cook','Contact: Jane Doe, jane@example.com','old',now(),now()) RETURNING id", source)
    await pool.execute("INSERT INTO robots(host, fetched_at, body) VALUES ('http://x',now(),'# Jane Doe\nDisallow: /a')")

    assert (await scrub_old.clean_files(pool, 2))["changed"] == 1
    new = await pool.fetchval("SELECT new_sha FROM raw_rehash WHERE old_sha=$1", dirty)
    assert new != dirty and await pool.fetchval("SELECT count(*) FROM captures WHERE sha256=$1", new) == 1
    assert rawstore.raw_path(dirty).exists()  # nothing is deleted before the references are right
    assert (await scrub_old.delete_old(pool))["still_named"] == 1
    await scrub_old.update_references(pool)
    assert (await pool.fetchval("SELECT pages FROM career_checks"))[0]["sha"] == new
    check = await pool.fetchrow("SELECT train_hashes, test_hashes FROM parser_checks")
    assert list(check) == [[new], [clean]]
    await scrub_old.delete_old(pool)
    left = {n for n, s in {"dirty": dirty, "waiting": waiting, "clean": clean, "pdf": pdf}.items()
            if rawstore.raw_path(s).exists()}
    assert left == {"waiting", "clean"} and b"Doe" not in rawstore.load(new)
    assert (await scrub_old.clean_files(pool, 2))["files"] == 0  # a second start finds nothing to do

    await scrub_old.clean_pages(2)
    assert "Doe" not in page.read_text()
    await scrub_old.clean_texts(pool, 2)
    row = await pool.fetchrow("SELECT description, desc_hash FROM jobs WHERE id=$1", job)
    assert "Doe" not in row["description"] and row["desc_hash"] != "old"
    assert await pool.fetchval("SELECT body FROM robots") == "Disallow: /a"


async def test_reread_restores_titles_and_keeps_closed_jobs(
        pool: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An old rule turned 'Contact Center Agent' into 'Contact [name removed]'."""
    monkeypatch.setattr(rawstore, "RAW", tmp_path / "raw")
    monkeypatch.setattr(scrub_old, "VAR", tmp_path)
    monkeypatch.setattr(scrub_old, "YOUNG", -5.0)
    source = await add_source(pool)
    feed = {"jobs": [{"id": 1, "title": "Contact Center Agent", "absolute_url": "https://example.com/1",
                      "location": {"name": "Riga"}, "updated_at": "2026-01-02T00:00:00Z",
                      "content": "&lt;p&gt;Answer calls. Contact: Jane Doe, jane@example.com&lt;/p&gt;"}],
            "meta": {"total": 1}}
    seen = datetime(2026, 1, 3, tzinfo=UTC)
    capture = await pool.fetchval(
        "INSERT INTO captures(source_id, origin, page_type, url, captured_at, sha256, bytes, parse_status) VALUES "
        "($1,'live','feed','https://boards-api.greenhouse.io/v1/boards/acme/jobs',$2,$3,1,'ok') RETURNING id",
        source, seen, save_old(json.dumps(feed).encode()))
    job = await pool.fetchval(
        "INSERT INTO jobs(source_id, external_id, url, title, title_norm, description, first_seen_at, last_seen_at, "
        "is_open, closed_at) VALUES ($1,'1','https://example.com/1','Contact [name removed]','contact','x',$2,$2,"
        "false,now()) RETURNING id", source, seen)
    await pool.execute("INSERT INTO job_snapshots(job_id, snapshot_date, origin, captured_at, capture_id, title) "
                       "VALUES ($1,'2026-01-03','live',$2,$3,'Contact [name removed]')", job, seen, capture)
    await scrub_old.clean_files(pool, 2)
    out = await scrub_old.reread(pool, 2)
    assert (out["captures"], out["compared"], out["different"]) == (1, 1, 0)
    row = await pool.fetchrow("SELECT title, description, is_open, closed_at FROM jobs WHERE id=$1", job)
    assert row["title"] == "Contact Center Agent" and "Jane" not in row["description"]
    assert row["is_open"] is False and row["closed_at"] is not None
    assert await pool.fetchval("SELECT title FROM job_snapshots") == "Contact Center Agent"
    assert await pool.fetchval("SELECT count(*) FROM requests") == 0


async def test_files_that_were_replaced_and_come_back(
        pool: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rawstore, "RAW", tmp_path / "raw")
    monkeypatch.setattr(scrub_old, "YOUNG", -5.0)
    source = await add_source(pool)
    version = scrub_old.pii_body.VERSION
    first, second = save_old(b"<p>one</p>"), save_old(b"<p>two</p>")
    dirty = save_old(b"<p>jane@example.com</p>")
    # Older rules replaced `first` by `second`, newer ones went back to `first`.
    await pool.executemany("INSERT INTO raw_rehash(old_sha, version, new_sha) VALUES ($1,$2,$3)",
                           [(first, version - 2, second), (second, version - 1, first)])
    for sha in (first, second):
        await _capture(pool, source, sha)
    await scrub_old.clean_files(pool, 1)
    assert {r[0] for r in await pool.fetch("SELECT sha256 FROM captures")} == {first}
    assert await pool.fetchval("SELECT count(*) FROM raw_rehash WHERE old_sha=$1 AND version=$2", first, version) == 1
    # The crawler stores a body once more that was cleaned before.
    await _capture(pool, source, dirty)
    await scrub_old.clean_files(pool, 1)
    clean = await pool.fetchval("SELECT new_sha FROM raw_rehash WHERE old_sha=$1", dirty)
    assert clean != dirty and await pool.fetchval("SELECT count(*) FROM captures WHERE sha256=$1", dirty) == 0
    await scrub_old.delete_old(pool)
    assert rawstore.raw_path(first).exists() and rawstore.raw_path(clean).exists()
    assert not rawstore.raw_path(second).exists() and not rawstore.raw_path(dirty).exists()


async def _capture(pool: Any, source: int, sha: str) -> None:
    n = await pool.fetchval("SELECT count(*) FROM captures")
    await pool.execute("INSERT INTO captures(source_id, origin, page_type, url, captured_at, sha256, bytes, parse_status) "
                       "VALUES ($1,'live','feed',$3,now(),$2,1,'ok')", source, sha, f"http://x/{n}")
