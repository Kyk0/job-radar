"""Load candidate companies (var/discovery/candidates.csv) into companies and sources."""

from __future__ import annotations

import csv
from pathlib import Path

import asyncpg

from ..config import ROOT, VAR
from ..parsers.registry import PLATFORMS
from ..text import norm_company


async def load_candidates(pool: asyncpg.Pool, path: Path | None = None,
                          allowed: set[str] | None = None) -> int:
    path = path or VAR / "discovery" / "candidates.csv"
    added = 0
    with path.open() as f:
        rows = [r for r in csv.DictReader(f) if r["kind"] in PLATFORMS]
    async with pool.acquire() as c, c.transaction():
        known = {(r["kind"], r["token"]) for r in await c.fetch("SELECT kind, token FROM sources")}
        with (ROOT / "excluded_boards.csv").open() as f:
            excluded = [(r["kind"], r["token"], r["reason"]) for r in csv.DictReader(f)]
        # Applied to boards that are loaded already, too. Their jobs are not ours to list.
        for kind, token, reason in excluded:
            source = await c.fetchval(
                "UPDATE sources SET status='disabled', status_reason=$3 WHERE kind=$1 AND token=$2 "
                "AND status<>'disabled' RETURNING id", kind, token, reason)
            await c.execute("DELETE FROM jobs WHERE source_id=$1", source)
            await c.execute("DELETE FROM source_snapshots WHERE source_id=$1", source)
            known.add((kind, token))
        for r in rows:
            kind, token = r["kind"], r["token"]
            if (allowed and kind not in allowed) or (kind, token) in known:
                continue
            known.add((kind, token))
            if kind == "personio":
                # acme.de and acme.com are the same tenant (checked: equal job ids); one is enough.
                name, _, tld = token.rpartition(".")
                if (kind, f"{name}.{'com' if tld == 'de' else 'de'}") in known:
                    continue
            company = await c.fetchval(
                "INSERT INTO companies(name, name_norm, origin) VALUES ($1,$2,'commoncrawl') "
                "RETURNING id", token, norm_company(token.replace("-", " ")))
            await c.execute(
                "INSERT INTO sources(company_id, kind, token, host_key, parser, discovered_via) "
                "VALUES ($1,$2,$3,$4,$2,$5)", company, kind, token, PLATFORMS[kind].host_key,
                "commoncrawl:" + r.get("last_seen_crawl", ""))
            added += 1
    return added
