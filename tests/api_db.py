"""Own test databases for the API and alert tests, so that other tests cannot disturb them."""

from __future__ import annotations

import itertools
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

import asyncpg

from jobradar import db
from jobradar.config import settings

_ids = itertools.count(1)


def database_dsn(suffix: str) -> str:
    return replace(settings, pg_db=f"{settings.pg_db}_{suffix}").dsn


@asynccontextmanager
async def fresh_database(suffix: str) -> AsyncIterator[str]:
    """A new migrated database, next to the one of the test session; dropped afterwards."""
    name = f"{settings.pg_db}_{suffix}"
    assert name.startswith("jobradar_test")  # never drop a real database
    admin = await asyncpg.connect(replace(settings, pg_db="postgres").dsn)
    drop = f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'
    try:
        await admin.execute(drop)
        await admin.execute(f'CREATE DATABASE "{name}"')
        await db.migrate(database_dsn(suffix))
        yield database_dsn(suffix)
    finally:
        await admin.execute(drop)
        await admin.close()


async def add_job(conn: asyncpg.Connection, company: str = "Acme", **values: Any) -> int:
    """Insert one job; everything that is not given gets a harmless default."""
    n = next(_ids)
    source = await conn.fetchval(
        "SELECT s.id FROM sources s JOIN companies c ON c.id=s.company_id WHERE c.name=$1", company)
    if source is None:
        source = await conn.fetchval(
            "WITH c AS (INSERT INTO companies(name, name_norm, origin) VALUES ($1, lower($1), 'test') "
            "RETURNING id) INSERT INTO sources(company_id, kind, token, host_key, parser, discovered_via) "
            "SELECT id, 'greenhouse', $1, 'test', 'test', 'test' FROM c RETURNING id", company)
    now = datetime.now(UTC)
    row = {"source_id": source, "external_id": str(n), "url": f"https://jobs.example/{n}", "title": "Job",
           "title_norm": "", "published_at": now, "first_seen_at": now, "last_seen_at": now,
           "seen_live": True, "is_open": True, "description": "Text."} | values
    names = ", ".join(row)
    marks = ", ".join(f"${i + 1}" for i in range(len(row)))
    job_id: int = await conn.fetchval(
        f"INSERT INTO jobs({names}) VALUES ({marks}) RETURNING id", *row.values())
    return job_id
