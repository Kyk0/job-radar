"""Turn accepted career sites into active sources: `python -m jobradar.discovery.register`.

A site gets here only after its parser passed the holdout test. Its terms of use are looked up first;
a ban on automated access means the site is not used, whatever the parser can do.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import re
from collections import Counter
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit

import asyncpg

from .. import db, rawstore
from ..parsers.registry import SITES
from ..pipeline.runs import finish_run, get_run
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
        "SET parser=EXCLUDED.parser, config=sources.config || EXCLUDED.config, needs_js=EXCLUDED.needs_js, status=EXCLUDED.status, "
        "status_reason=EXCLUDED.status_reason RETURNING id",
        row["company_id"], row["listing_url"], site_key(urlsplit(row["listing_url"]).hostname or ""), status, reason,
        "jsonld" if generic else f"site:{row['site']}", row["needs_js"], config)
    await pool.execute("UPDATE parser_attempts SET source_id=$2 WHERE site=$1", row["site"], source_id)
    return source_id


async def mark_partial(pool: asyncpg.Pool) -> int:
    """Some career pages show only a selection (featured jobs, or a list that loads more by script). If the
    page or the sitemap names many more jobs than we got, the source is never used to say a job is gone."""
    rows = await pool.fetch(
        """
        WITH n AS (
          SELECT s.id, count(j.id) AS jobs,
                 (SELECT jsonb_array_length(k.sitemap_jobs) FROM career_checks k WHERE k.company_id=s.company_id) AS sitemap,
                 (SELECT max((c.meta->>'expected')::int) FROM captures c WHERE c.source_id=s.id AND c.origin='live') AS stated
          FROM sources s JOIN jobs j ON j.source_id=s.id AND j.is_open
          WHERE s.kind='career_page' GROUP BY s.id)
        UPDATE sources s SET config = jsonb_set(s.config, '{meta}', coalesce(s.config->'meta','{}') || '{"partial": true}')
        FROM n WHERE n.id=s.id AND s.config->'meta'->'partial' IS NULL
          AND (coalesce(n.stated,0) > 1.5 * n.jobs OR (n.sitemap >= 10 AND n.sitemap > 2 * n.jobs))
        RETURNING s.id
        """)
    ids = [r["id"] for r in rows]
    await pool.execute(
        "UPDATE captures SET meta = meta || '{\"partial\": true, \"complete\": false}' "
        "WHERE source_id = ANY($1) AND origin='live' AND page_type<>'detail'", ids)
    return len(ids)


OWN_HOST = re.compile(r"(?:careers?|karjera|karriere?|karriar|jobs?|jobb|darbs|tyopaikat|recrutement|carriere|emploi)\.", re.I)


async def add_teamtailor_sites(pool: asyncpg.Pool) -> int:
    """Teamtailor career sites under the company's own domain have the same documented /jobs.rss feed. They
    are a platform, so they get their own kind and are never counted as company career pages."""
    rows = await pool.fetch(
        "SELECT company_id, career_url FROM career_checks WHERE platform='teamtailor (own domain)' "
        "AND NOT EXISTS (SELECT 1 FROM sources s WHERE s.kind='teamtailor_site' AND s.company_id=career_checks.company_id)")
    added = 0
    for r in rows:
        p = urlsplit(r["career_url"] or "")
        if not OWN_HOST.match(p.netloc):
            continue
        feed = f"https://{p.netloc}/jobs.rss?per_page=100&offset=0"
        tag = await pool.execute(
            "INSERT INTO sources(company_id, kind, token, host_key, parser, config, discovered_via) "
            "VALUES ($1,'teamtailor_site',$2,'teamtailor.com','teamtailor',$3,'wikidata') ON CONFLICT DO NOTHING",
            r["company_id"], p.netloc, {"start_urls": [feed]})
        added += int(tag.split()[-1])
    return added


async def prune(pool: asyncpg.Pool) -> int:
    """Keep parsers/sites equal to the parsers in use, and switch off sites that were ruled out later."""
    await pool.execute(
        "UPDATE sources s SET status='disabled', status_reason=k.outcome || ': ' || coalesce(k.platform, k.detail, '') "
        "FROM career_checks k WHERE s.kind='career_page' AND s.status='active' AND k.company_id=s.company_id "
        "AND k.outcome<>'candidate'")
    used = {r["parser"].removeprefix("site:") for r in await pool.fetch(
        "SELECT parser FROM sources WHERE kind='career_page' AND status='active' AND parser LIKE 'site:%'")}
    waiting = {r["site"] for r in await pool.fetch(
        "SELECT a.site FROM parser_attempts a JOIN career_checks k ON k.site=a.site "
        "WHERE a.status='accepted' AND a.source_id IS NULL AND k.outcome='candidate'")}
    extra = [f for f in SITES.glob("*.py") if f.stem not in used | waiting]
    for f in extra:  # every version stays under var/parser_agent/attempts
        f.unlink()
    return len(extra)


async def run() -> Counter[str]:
    pool = await db.create_pool(8)
    run_id = await get_run(pool, "validate", f"validate:career:{datetime.now(UTC).date()}")
    client = SiteClient(pool, run_id)
    rows = await pool.fetch(
        "SELECT DISTINCT ON (k.company_id) k.*, a.attempt FROM career_checks k "
        "JOIN parser_attempts a ON a.site=k.site AND a.status='accepted' "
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
    counts["teamtailor sites added"] = await add_teamtailor_sites(pool)
    counts["unused parsers removed"] = await prune(pool)
    counts["marked as partial lists"] = await mark_partial(pool)
    await client.http.aclose()
    await finish_run(pool, run_id)
    await pool.close()
    return counts


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    argparse.ArgumentParser(description=__doc__).parse_args()
    print(dict(asyncio.run(run())))


if __name__ == "__main__":
    main()
