"""Find boards that are a second address of another board and drop them.

On Ashby, Greenhouse, Personio, Recruitee and Teamtailor a job id is unique on the whole platform, and one company can
have several addresses (acme.jobs.personio.de and .com, a renamed board, a regional sub-board).
Rule: if every open job of board B also exists under the same id on board A of the same platform,
B adds nothing. B is disabled and its copies are deleted, so companies and jobs are not counted twice.
Of two equal boards the older source row stays.
"""

from __future__ import annotations

import asyncio
import json

import asyncpg

from .. import db

GLOBAL_ID_KINDS = ["ashby", "greenhouse", "personio", "recruitee", "teamtailor", "teamtailor_site"]

FIND = """
WITH n AS (
  SELECT j.source_id, replace(s.kind, '_site', '') AS kind, count(*) AS jobs
  FROM jobs j JOIN sources s ON s.id=j.source_id
  WHERE j.is_open AND s.kind = ANY($1) AND s.status <> 'disabled' GROUP BY 1, 2),
shared AS (
  SELECT a.source_id AS keep, b.source_id AS mirror, count(*) AS jobs
  FROM jobs a JOIN jobs b ON b.external_id=a.external_id AND b.source_id<>a.source_id AND b.is_open
  JOIN n na ON na.source_id=a.source_id JOIN n nb ON nb.source_id=b.source_id AND nb.kind=na.kind
  WHERE a.is_open GROUP BY 1, 2)
SELECT DISTINCT ON (mirror) mirror, keep FROM shared
JOIN n nm ON nm.source_id=mirror JOIN n nk ON nk.source_id=keep
WHERE shared.jobs = nm.jobs AND (nk.jobs > nm.jobs OR keep < mirror)
ORDER BY mirror, nk.jobs DESC, keep
"""


async def drop_mirrors(pool: asyncpg.Pool) -> dict[str, int]:
    async with pool.acquire() as c, c.transaction():
        rows = await c.fetch(FIND, GLOBAL_ID_KINDS)
        ids = [r["mirror"] for r in rows]
        await c.executemany(
            "UPDATE sources SET status='disabled', status_reason='mirror of source ' || $2::text "
            "WHERE id=$1", [(r["mirror"], str(r["keep"])) for r in rows])
        jobs = await c.execute("DELETE FROM jobs WHERE source_id = ANY($1::bigint[])", ids)
        await c.execute("DELETE FROM source_snapshots WHERE source_id = ANY($1::bigint[])", ids)
    return {"mirrors": len(ids), "copies_deleted": int(jobs.split()[-1])}


async def main() -> None:
    pool = await db.create_pool(2)
    print(json.dumps(await drop_mirrors(pool)))
    await pool.close()


if __name__ == "__main__":
    asyncio.run(main())
