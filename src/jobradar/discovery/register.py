"""Turn accepted career sites into active sources: `python -m jobradar.discovery.register`.

A site gets here only after its parser passed the holdout test. Its terms of use are looked up first;
a ban on automated access means the site is not used, whatever the parser can do.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
from collections import Counter
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit

import asyncpg

from .. import db, rawstore
from ..pipeline.runs import get_run
from .career_pages import Page, SiteClient, site_key
from .terms import check_terms

log = logging.getLogger("jobradar.register")


async def register(pool: asyncpg.Pool, row: asyncpg.Record, terms: dict[str, Any]) -> int | None:
    generic = row["attempt"] == 0
    # The generic parser needs to know what a job link looks like; the crawler passes this meta along.
    config: dict[str, Any] = {"start_urls": [row["listing_url"]]}
    if generic:
        config["meta"] = {"link_re": row["link_re"]}
    await pool.execute("UPDATE career_checks SET terms=$2 WHERE company_id=$1", row["company_id"], terms)
    status, reason = ("disabled", "terms of use") if terms["ban"] else ("active", None)
    source_id: int | None = await pool.fetchval(
        "INSERT INTO sources(company_id, kind, token, host_key, status, status_reason, parser, needs_js, config, "
        "discovered_via) VALUES ($1,'career_page',$2,$3,$4,$5,$6,$7,$8,'wikidata') ON CONFLICT (kind, token) DO UPDATE "
        "SET parser=EXCLUDED.parser, config=EXCLUDED.config, needs_js=EXCLUDED.needs_js, status=EXCLUDED.status, "
        "status_reason=EXCLUDED.status_reason RETURNING id",
        row["company_id"], row["listing_url"], site_key(urlsplit(row["listing_url"]).hostname or ""), status, reason,
        "jsonld" if generic else f"site:{row['site']}", row["needs_js"], config)
    await pool.execute("UPDATE parser_attempts SET source_id=$2 WHERE site=$1", row["site"], source_id)
    return source_id


async def run() -> Counter[str]:
    pool = await db.create_pool(8)
    run_id = await get_run(pool, "validate", f"validate:career:{datetime.now(UTC).date()}")
    client = SiteClient(pool, run_id)
    rows = await pool.fetch(
        "SELECT DISTINCT ON (k.company_id) k.*, a.attempt FROM career_checks k JOIN parser_attempts a ON a.site=k.site AND a.status='accepted' "
        "WHERE a.source_id IS NULL AND k.outcome='candidate' "
        # Sister companies often share one career page: it is one source.
        "AND NOT EXISTS (SELECT 1 FROM career_checks o JOIN parser_attempts oa ON oa.site=o.site "
        "  AND oa.status='accepted' WHERE o.outcome='candidate' AND o.company_id<k.company_id "
        "  AND split_part(o.listing_url,'?',1)=split_part(k.listing_url,'?',1)) ORDER BY k.company_id, a.attempt")
    counts: Counter[str] = Counter()

    async def one(row: asyncpg.Record) -> None:
        saved = row["pages"][0]
        page = Page(saved["url"], saved["final_url"], 200, rawstore.load(saved["sha"]))
        try:
            terms = await check_terms(client, page)
            await register(pool, row, terms)
        except Exception:
            log.exception("%s", row["site"])
            counts["error"] += 1
            return
        counts[terms["result"]] += 1

    await asyncio.gather(*(one(r) for r in rows))
    await client.http.aclose()
    await pool.close()
    return counts


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    argparse.ArgumentParser(description=__doc__).parse_args()
    print(dict(asyncio.run(run())))


if __name__ == "__main__":
    main()
