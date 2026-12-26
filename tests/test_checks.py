"""Data checks: each kind of problem is found, and running twice gives the same rows."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest

from jobradar.pipeline import checks, runs

from .conftest import add_source
from .test_loading import DAY1, board, capture


async def issues(pool: Any, key: str) -> dict[tuple[int | None, str], Any]:
    await checks.run(pool, key)
    return {(r["source_id"], r["check_name"]): r for r in await pool.fetch(
        "SELECT q.* FROM quality_issues q JOIN runs r ON r.id=q.run_id WHERE run_key=$1", key)}


async def test_values(pool: Any) -> None:
    s = await add_source(pool)
    await capture(pool, s, board(list(range(20))), DAY1, "live:a")
    bad = {
        0: "published_at='1999-01-01'", 1: "published_at=now()+interval '9 days'",
        2: "salary_min=9, salary_max=5",
        3: "salary_max=40, salary_currency='USD', salary_period='year'",
        4: "title='Apply now', title_norm='apply now'",
        5: "url='javascript:void(0)'", 6: "description='Write to jane@example.com'",
        7: "title='Initiativbewerbung', title_norm='initiativbewerbung'",
        8: "salary_max=40, salary_currency='USD', salary_period='hour'"}
    for n, change in bad.items():
        await pool.execute(f"UPDATE jobs SET {change} WHERE external_id=$1", str(n))
    found = await issues(pool, "live:a")
    for name, count in {"published_before_2000": 1, "published_in_future": 1, "salary_min_above_max": 1,
                        "salary_absurd": 1, "title_suspect": 1, "bad_url": 1, "contact_data_left": 1,
                        "talent_pool_not_a_job": 1, "missing_published_at": 18}.items():
        assert found[s, name]["affected"] == found[None, name]["affected"] == count, name
    assert (s, "missing_description") not in found and (s, "missing_location") not in found
    assert found[None, "missing_published_at"]["severity"] == "warning"  # 90% of all jobs
    again = await issues(pool, "live:a")
    assert again.keys() == found.keys()
    # Once the data is right, the finding goes away.
    await pool.execute("UPDATE jobs SET url='http://x.test/5' WHERE external_id='5'")
    assert (s, "bad_url") not in await issues(pool, "live:a")


async def test_sudden_drop_and_page_count(pool: Any) -> None:
    s = await add_source(pool)
    for n, ids in enumerate([list(range(18)), [1, 2, 3, 4, 5]]):
        body = board(ids, total=len(ids) + 2 * n)
        await runs.finalize_sources(
            pool, await capture(pool, s, body, DAY1 + timedelta(days=n), f"live:{n}") or 0)
    assert (s, "sudden_drop") not in await issues(pool, "live:0")
    found = await issues(pool, "live:1")
    assert found[s, "sudden_drop"]["detail"]["before"] == 18
    assert found[s, "count_differs_from_page"]["detail"] == {"expected": 7, "found": 5}


async def test_mirror_source(pool: Any) -> None:
    a, b, c = [await add_source(pool, token=t) for t in ("one", "two", "three")]
    for s, ids in ((a, [1, 2, 3]), (b, [1, 2, 3]), (c, [8, 9])):
        await capture(pool, s, board(ids), DAY1, "live:a", url=f"http://x.test/{s}")
    found = await issues(pool, "live:a")
    assert found[b, "mirror_source"]["detail"] == {"same_as": a}
    assert (a, "mirror_source") not in found and (c, "mirror_source") not in found


@pytest.mark.parametrize(("broken", "severity"), [(1, "info"), (4, "error")])
async def test_only_a_broad_failure_is_an_error(pool: Any, broken: int, severity: str) -> None:
    for n in range(10):
        s = await add_source(pool, token=f"s{n}")
        await pool.execute("UPDATE sources SET last_ok_at=now()-interval '1 day' WHERE id=$1", s)
        await capture(pool, s, b"<html>" if n < broken else board([1]), DAY1, "live:a",
                      url=f"http://x.test/{n}")
    found = await issues(pool, "live:a")
    assert found[None, "source_failed"]["affected"] == broken
    assert found[None, "source_failed"]["severity"] == severity
    assert found[None, "parse_error"]["severity"] == severity
