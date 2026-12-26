"""Keep the disk use bounded: delete the oldest raw bodies of live runs.

    python -m jobradar.pipeline.cleanup [--keep-days 7]

Only files go, never table rows: jobs and snapshots stay. Bodies from the archive stay as well.
A body is deleted if every live capture that uses it is older than the limit. If var/ is still
above its size cap, the limit gets shorter, down to one day.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os

import asyncpg

from .. import db, rawstore
from ..config import VAR, settings

OLD = """
SELECT sha256 FROM captures GROUP BY sha256
HAVING bool_and(origin='live' AND parse_status IN ('ok','empty'))
   AND max(captured_at) < now() - make_interval(days => $1)
"""


def var_size_gb() -> float:
    total = 0
    for folder, _, files in os.walk(VAR):
        for name in files:
            try:
                total += os.lstat(os.path.join(folder, name)).st_blocks * 512
            except FileNotFoundError:  # a temporary file of a running step
                continue
    return total / 1e9


async def cleanup(pool: asyncpg.Pool, keep_days: int) -> dict[str, float]:
    deleted = 0
    for days in range(keep_days, 0, -1):
        for row in await pool.fetch(OLD, days):
            path = rawstore.raw_path(row["sha256"])
            if path.exists():
                path.unlink()
                deleted += 1
        size = var_size_gb()
        if size <= settings.var_max_gb:
            break
    return {"deleted_files": deleted, "kept_days": days, "var_gb": round(size, 2)}


async def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--keep-days", type=int, default=7)
    pool = await db.create_pool(2)
    print(json.dumps(await cleanup(pool, p.parse_args().keep_days)))
    await pool.close()


if __name__ == "__main__":
    asyncio.run(main())
