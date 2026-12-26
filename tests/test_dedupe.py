"""What counts as a duplicate, and what must not."""

from __future__ import annotations

import random
from typing import Any

from jobradar.pipeline import dedupe
from jobradar.pipeline.dedupe import components, location_matches, same_opening
from jobradar.text import desc_hash, norm_location, norm_title, simhash

from .conftest import add_source


def words(seed: str, n: int = 200) -> str:
    rnd = random.Random(seed)
    return " ".join("".join(rnd.choices("abcdefghijklmnop", k=6)) for _ in range(n))


async def add_job(pool: Any, source: int, text: str, title: str = "Data Engineer",
                  location: str = "Berlin, Germany", country: str | None = "DE",
                  department: str | None = None, is_open: bool = True) -> int:
    n = await pool.fetchval("SELECT count(*) FROM jobs")
    return int(await pool.fetchval(
        "INSERT INTO jobs(source_id, external_id, url, title, title_norm, location_raw, location_norm, "
        "country, department, description, desc_hash, simhash, first_seen_at, last_seen_at, is_open) "
        "VALUES ($1,$2,'http://x.test',$3,$4,$5,$6,$7,$8,$9,$10,$11,now(),now(),$12) RETURNING id",
        source, str(n), title, norm_title(title), location, norm_location(location), country, department,
        text, desc_hash(text), simhash(text), is_open))


async def pairs(pool: Any) -> set[tuple[int, int, str, str]]:
    await dedupe.run(pool)
    return {(r["job_a"], r["job_b"], r["scope"], r["rule"]) for r in
            await pool.fetch("SELECT * FROM duplicate_pairs")}


async def test_within_one_source(pool: Any) -> None:
    s = await add_source(pool)
    text = words("a")
    a = await add_job(pool, s, text)
    b = await add_job(pool, s, text, title="Data Engineer (m/w/d)")
    c = await add_job(pool, s, text)
    await add_job(pool, s, text, location="Munich, Germany")    # another city: multi-location posting
    await add_job(pool, s, text, title="Data Analyst")          # one text for two roles
    await add_job(pool, s, text, department="Store 0448")       # another store
    await add_job(pool, s, text, is_open=False)
    await add_job(pool, s, "Join our team of nice people today " * 4)  # short boilerplate ...
    await add_job(pool, s, "Join our team of nice people today " * 4)  # ... proves nothing
    # A group of three keeps two pairs, both to its lowest id.
    assert await pairs(pool) == {(a, b, "within_source", "same_text"), (a, c, "within_source", "same_text")}
    groups = await pool.fetch("SELECT id FROM jobs WHERE dup_group=$1 ORDER BY id", a)
    assert [r["id"] for r in groups] == [a, b, c]
    assert await pool.fetchval("SELECT count(*) FROM jobs WHERE dup_group IS NOT NULL") == 3


async def test_between_sources(pool: Any) -> None:
    s1, s2 = await add_source(pool), await add_source(pool, token="sub", company="Acme Subsidiary")
    text = words("b")
    a = await add_job(pool, s1, text, location="Chicago, IL", country="US")
    b = await add_job(pool, s2, text, location="Chicago, IL, US", country="US")
    c = await add_job(pool, s1, words("c"))
    d = await add_job(pool, s2, words("c"))
    await add_job(pool, s1, words("d"), location="Berlin")
    await add_job(pool, s2, words("d"), location="Paris", country="FR")
    # "Berlin; Hamburg" fits both separate ads, so it is not used to join them.
    await add_job(pool, s1, words("e"), location="Berlin")
    await add_job(pool, s1, words("e"), location="Hamburg")
    await add_job(pool, s2, words("e"), location="Berlin; Hamburg")
    assert await pairs(pool) == {(a, b, "cross_source", "same_text"), (c, d, "cross_source", "same_text")}


async def test_two_stores_on_two_boards_stay_two_groups(pool: Any) -> None:
    s1, s2 = await add_source(pool), await add_source(pool, token="t2")
    text = words("f")
    ids = [await add_job(pool, s, text, department=d) for s in (s1, s2) for d in ("Store 1", "Store 2")]
    assert {p[:2] for p in await pairs(pool)} == {(ids[0], ids[2]), (ids[1], ids[3])}


async def test_near_text(pool: Any) -> None:
    s = await add_source(pool)
    text = words("g", 600)
    a = await add_job(pool, s, text)
    b = await add_job(pool, s, text + " #LI-Remote")
    await add_job(pool, s, text + " 45000")       # another pay
    await add_job(pool, s, text + " Westgate")    # another place in the text
    assert await pairs(pool) == {(a, b, "within_source", "near_text")}


async def test_result_is_replaced_not_added(pool: Any) -> None:
    s = await add_source(pool)
    a = await add_job(pool, s, words("h"))
    b = await add_job(pool, s, words("h"))
    first = await dedupe.run(pool)
    assert (first["groups"], first["jobs_updated"]) == (1, 2)
    assert (await dedupe.run(pool))["jobs_updated"] == 0
    await pool.execute("UPDATE jobs SET is_open=false WHERE id=$1", b)
    assert (await dedupe.run(pool))["groups"] == 0
    assert await pool.fetchval("SELECT count(*) FROM duplicate_pairs") == 0
    assert await pool.fetchval("SELECT dup_group FROM jobs WHERE id=$1", a) is None


def test_same_opening() -> None:
    assert same_opening("Good pay for You!", "good pay for you.")
    assert not same_opening("pay 20 dollars", "pay 25 dollars")
    assert not same_opening("work at Westgate mall", "work at Eastgate mall")


def test_location_matches() -> None:
    def loc(text: str, country: str | None = None) -> dict[str, Any]:
        return {"location_norm": norm_location(text), "country": country}
    assert location_matches(loc("Austin, TX"), loc("Austin, TX, US"))
    assert not location_matches(loc("Berlin"), loc("Munich"))
    assert not location_matches(loc("London", "GB"), loc("London, ON", "CA"))
    assert not location_matches(loc(""), loc("Berlin"))


def test_components() -> None:
    assert components([(5, 9), (2, 5), (7, 8)]) == {2: 2, 5: 2, 9: 2, 7: 7, 8: 7}
