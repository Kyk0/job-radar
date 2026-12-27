"""Old raw files and texts are cleaned in place, and every reference follows."""

# ruff: noqa: E501
from __future__ import annotations

import hashlib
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
