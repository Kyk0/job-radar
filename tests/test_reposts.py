"""Repost rules on simulated snapshots, in the throwaway test database only."""

from datetime import UTC, date, datetime

import asyncpg

from jobradar.pipeline.reposts import recompute
from tests.conftest import add_source

D = [date(2026, m, 1) for m in range(1, 8)]
TEXT, OTHER = "a" * 64, "b" * 64


class World:
    def __init__(self, pool: asyncpg.Pool, source_id: int) -> None:
        self.pool, self.source_id = pool, source_id
        self.jobs: dict[str, int] = {}

    async def job(self, ext: str, title: str = "engineer", text: str | None = TEXT, sim: int | None = None,
                  published: date | None = None, place: str = "berlin") -> int:
        now = datetime(2026, 1, 1, tzinfo=UTC)
        pub = datetime(published.year, published.month, published.day, tzinfo=UTC) if published else None
        self.jobs[ext] = await self.pool.fetchval(
            "INSERT INTO jobs(source_id, external_id, url, title, title_norm, location_norm, desc_hash, "
            "simhash, published_at, first_seen_at, last_seen_at) "
            "VALUES ($1,$2,'u',$3,$3,$4,$5,$6,$7,$8,$8) RETURNING id",
            self.source_id, ext, title, place, text, sim, pub, now)
        return self.jobs[ext]

    async def day(self, day: date, *present: str, complete: bool = True, origin: str = "archive") -> None:
        at = datetime(day.year, day.month, day.day, 12, tzinfo=UTC)
        cap = await self.pool.fetchval(
            "INSERT INTO captures(source_id, origin, page_type, url, captured_at, sha256, bytes) "
            "VALUES ($1,$2,'listing','u',$3,'x',1) RETURNING id", self.source_id, origin, at)
        await self.pool.execute(
            "INSERT INTO source_snapshots(source_id, snapshot_date, origin, captured_at, job_count, "
            "complete) VALUES ($1,$2,$3,$4,$5,$6)",
            self.source_id, day, origin, at, len(present), complete)
        for ext in present:
            await self.pool.execute(
                "INSERT INTO job_snapshots(job_id, snapshot_date, origin, captured_at, capture_id, title) "
                "VALUES ($1,$2,$3,$4,$5,'t')", self.jobs[ext], day, origin, at, cap)


async def world(pool: asyncpg.Pool) -> World:
    w = World(pool, await add_source(pool))
    await w.job("other", "accountant", OTHER)  # keeps the lists from being empty
    return w


async def test_reopened(pool: asyncpg.Pool) -> None:
    w = await world(pool)
    a = await w.job("a")
    await w.day(D[0], "a", "other")
    await w.day(D[1], "other")
    await w.day(D[2], "other")
    await w.day(D[3], "a", "other", origin="live")
    for _ in range(2):  # a second run gives the same table
        assert await recompute(pool) == {"sources": 1, "reopened": 1, "new_id_same_text": 0}
    row = await pool.fetchrow("SELECT * FROM reposts")
    assert (row["old_job_id"], row["new_job_id"]) == (a, a)
    assert (row["gone_seen_on"], row["back_seen_on"]) == (D[1], D[3])


async def test_gap_without_a_complete_list_proves_nothing(pool: asyncpg.Pool) -> None:
    w = await world(pool)
    await w.job("a")
    await w.day(D[0], "a", "other")
    await w.day(D[1], "other", complete=False)  # cut off or first page of many
    await w.day(D[2], complete=True)            # an empty page
    await w.day(D[3], "a", "other")
    await w.day(D[4], "a", "other")
    assert await recompute(pool) == {"sources": 1, "reopened": 0, "new_id_same_text": 0}


async def test_two_complete_days_are_not_enough(pool: asyncpg.Pool) -> None:
    w = await world(pool)
    await w.job("a")
    await w.day(D[0], "a", "other")
    await w.day(D[1], "other")
    await w.day(D[2], "a", complete=False)
    assert await recompute(pool) == {"sources": 0, "reopened": 0, "new_id_same_text": 0}


async def replaced(pool: asyncpg.Pool, w: World, gap: bool = True) -> int:
    """Job a, then a list without it, then job b."""
    await w.day(D[0], "a", "other")
    await w.day(D[1], *(["other"] if gap else ["other", "b"]))
    await w.day(D[2], "b", "other")
    return (await recompute(pool))["new_id_same_text"]


async def test_new_id_same_text(pool: asyncpg.Pool) -> None:
    w = await world(pool)
    a, b = await w.job("a"), await w.job("b", published=D[2])
    assert await replaced(pool, w) == 1
    row = await pool.fetchrow("SELECT * FROM reposts")
    assert (row["old_job_id"], row["new_job_id"], row["gone_seen_on"]) == (a, b, D[1])


async def test_new_id_seen_in_the_first_list_without_the_old_one(pool: asyncpg.Pool) -> None:
    w = await world(pool)
    await w.job("a")
    await w.job("b")
    assert await replaced(pool, w, gap=False) == 1


async def test_nearly_equal_text_counts_and_other_text_does_not(pool: asyncpg.Pool) -> None:
    w = await world(pool)
    await w.job("a", text=TEXT, sim=0b1111)
    await w.job("b", text=OTHER, sim=0b0001)  # 3 bits differ
    assert await replaced(pool, w) == 1
    await pool.execute("UPDATE jobs SET simhash=-1 WHERE external_id='b'")
    assert (await recompute(pool))["new_id_same_text"] == 0


async def test_unknown_text_is_only_a_candidate(pool: asyncpg.Pool) -> None:
    w = await world(pool)
    await w.job("a", text=None)
    await w.job("b")
    assert await replaced(pool, w) == 0
    assert await pool.fetchval("SELECT count(*) FROM repost_candidates WHERE text_match IS NULL") == 1


async def test_job_published_before_the_old_one_was_gone(pool: asyncpg.Pool) -> None:
    w = await world(pool)
    await w.job("a")
    await w.job("b", published=date(2025, 12, 1))
    assert await replaced(pool, w) == 0


async def test_start_of_the_new_job_unknown(pool: asyncpg.Pool) -> None:
    """The old job was last seen on an incomplete page, so b may already have been open then."""
    w = await world(pool)
    await w.job("a")
    await w.job("b")
    await w.day(D[0], "a", complete=False)
    for d in D[1:4]:
        await w.day(d, "b", "other")
    assert await recompute(pool) == {"sources": 1, "reopened": 0, "new_id_same_text": 0}


async def test_parallel_openings_are_left_out(pool: asyncpg.Pool) -> None:
    w = await world(pool)
    for ext in ("a", "b", "c"):
        await w.job(ext)
    await w.day(D[0], "a", "c", "other")  # two equal jobs open on one day
    await w.day(D[1], "c", "other")
    await w.day(D[2], "b", "other")
    assert await recompute(pool) == {"sources": 1, "reopened": 0, "new_id_same_text": 0}


async def test_other_place_is_another_job(pool: asyncpg.Pool) -> None:
    w = await world(pool)
    await w.job("a")
    await w.job("b", place="paris")
    assert await replaced(pool, w) == 0
