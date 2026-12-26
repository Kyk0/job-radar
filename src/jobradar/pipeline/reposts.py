"""Find reposted jobs by comparing snapshots of the same source.

    python -m jobradar.pipeline.reposts

Live and archived snapshots are used together. The rules are strict, because an archive is a sample:

* Only a COMPLETE list (all open jobs of the source on one page set, at least one job) can say that a
  job was not there. A missing copy, a cut-off page or the first page of many says nothing.
* Only sources with at least three complete days count, for the found reposts and for the totals.
* reopened: a job id was seen on day A, was missing from a complete list on a later day B, and was seen
  again on day C after B.
* new_id_same_text: a job was last seen on day A and missing from a complete list on day B. Another id
  of the same source with the same normalised title and place started after A and was first seen on B or
  later. Their texts are equal, or differ in at most 3 of 64 simhash bits.
* If the text of one side is unknown, the pair is NOT counted. reports/reposts.sql shows such pairs
  separately as "same title and place under a new id", which is only a weak sign.
* If two jobs with the same title and place were ever open on the same day in a source, the whole group
  is left out: that is a company with several openings, not a repost.

What this cannot see: a job that closed and came back between two snapshots, and a repost with a new
title or a rewritten text. The numbers are therefore a lower limit.

The table is rebuilt in one transaction, so running this twice gives the same rows. The SQL parts live in
views (migration 0010), because the report needs them as well.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import asyncpg

from ..db import create_pool

REOPENED = """
INSERT INTO reposts(source_id, old_job_id, new_job_id, kind, gone_seen_on, back_seen_on, evidence)
WITH seen AS (
  SELECT source_id, job_id, day, lead(day) OVER (PARTITION BY job_id ORDER BY day) AS next_day
  FROM repost_job_days)
SELECT s.source_id, s.job_id, s.job_id, 'reopened', min(c.day), s.next_day,
       jsonb_build_object('last_seen_before', s.day, 'complete_lists_without_it', count(*))
FROM seen s JOIN complete_days c ON c.source_id = s.source_id AND c.day > s.day AND c.day < s.next_day
GROUP BY s.source_id, s.job_id, s.day, s.next_day
"""

NEW_ID = """
INSERT INTO reposts(source_id, old_job_id, new_job_id, kind, gone_seen_on, back_seen_on, evidence)
SELECT source_id, old_job_id, new_job_id, 'new_id_same_text', gone_day, back_day,
       jsonb_build_object('last_seen_before', old_last_day, 'same_hash', same_hash,
                          'simhash_distance', simhash_distance)
FROM repost_candidates WHERE text_match
"""


async def recompute(pool: asyncpg.Pool) -> dict[str, int]:
    async with pool.acquire() as c, c.transaction():
        await c.execute("DELETE FROM reposts")
        reopened = await c.execute(REOPENED)
        new_id = await c.execute(NEW_ID)
        sources = await c.fetchval("SELECT count(*) FROM repost_sources")
    return {"sources": sources, "reopened": int(reopened.split()[-1]),
            "new_id_same_text": int(new_id.split()[-1])}


async def main_async() -> dict[str, Any]:
    pool = await create_pool(2)
    try:
        return await recompute(pool)
    finally:
        await pool.close()


if __name__ == "__main__":
    print(json.dumps(asyncio.run(main_async())))
