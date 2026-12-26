"""Database access: connection pool and a small forward-only migration runner."""

from __future__ import annotations

import json
from typing import Any

import asyncpg

from .config import ROOT, settings


async def _init(conn: asyncpg.Connection) -> None:
    await conn.set_type_codec("jsonb", encoder=json.dumps, decoder=json.loads, schema="pg_catalog")


async def create_pool(size: int = 10, dsn: str | None = None) -> asyncpg.Pool:
    return await asyncpg.create_pool(
        dsn or settings.dsn, min_size=1, max_size=size, init=_init, command_timeout=600
    )


async def connect(dsn: str | None = None) -> asyncpg.Connection:
    conn = await asyncpg.connect(dsn or settings.dsn)
    await _init(conn)
    return conn


async def migrate(dsn: str | None = None) -> list[str]:
    """Apply migrations/*.sql in name order. Each file runs once, in its own transaction."""
    conn: Any = await connect(dsn)
    applied: list[str] = []
    try:
        # Two processes may start at once; the lock makes the second one wait and then do nothing.
        await conn.execute("SELECT pg_advisory_lock(727001)")
        await conn.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations "
            "(name text PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())"
        )
        done = {r["name"] for r in await conn.fetch("SELECT name FROM schema_migrations")}
        for path in sorted((ROOT / "migrations").glob("*.sql")):
            if path.name in done:
                continue
            async with conn.transaction():
                await conn.execute(path.read_text())
                await conn.execute("INSERT INTO schema_migrations(name) VALUES ($1)", path.name)
            applied.append(path.name)
    finally:
        await conn.close()
    return applied
