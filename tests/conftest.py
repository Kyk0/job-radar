"""Shared fixtures. Tests never touch the real database: before jobradar is imported, the settings
are pointed at a throwaway database derived from JR_TEST_DB and at a temporary raw directory."""

from __future__ import annotations

import os
import tempfile

_BASE = os.environ.get("JR_TEST_DB", "jobradar_test")
if not _BASE.startswith("jobradar_test"):
    raise RuntimeError("JR_TEST_DB must start with jobradar_test")
TEST_DB = f"{_BASE}_{os.getpid()}"
os.environ["JR_PG_DB"] = TEST_DB
os.environ["JR_VAR"] = tempfile.mkdtemp(prefix="jobradar-test-")
os.environ["JR_DISK_MIN_FREE_GB"] = "0"

import shutil  # noqa: E402
from collections.abc import AsyncIterator, Iterator  # noqa: E402
from dataclasses import replace  # noqa: E402

import asyncpg  # noqa: E402
import pytest  # noqa: E402

from jobradar import db  # noqa: E402
from jobradar.config import settings  # noqa: E402
from jobradar.mockserver import MockServer  # noqa: E402


async def _admin(*statements: str) -> None:
    conn = await asyncpg.connect(replace(settings, pg_db="postgres").dsn)
    try:
        for s in statements:
            await conn.execute(s)
    finally:
        await conn.close()


@pytest.fixture(scope="session", autouse=True)
def _tmp_var() -> Iterator[None]:
    yield
    shutil.rmtree(os.environ["JR_VAR"], ignore_errors=True)


@pytest.fixture(scope="session")
def test_db() -> Iterator[str]:
    """A migrated, empty database that lives as long as the test session."""
    import asyncio

    assert settings.pg_db == TEST_DB
    asyncio.run(_admin(f'DROP DATABASE IF EXISTS "{TEST_DB}"', f'CREATE DATABASE "{TEST_DB}"'))
    asyncio.run(db.migrate())
    yield settings.dsn
    asyncio.run(_admin(f'DROP DATABASE IF EXISTS "{TEST_DB}" WITH (FORCE)'))


@pytest.fixture
async def pool(test_db: str) -> AsyncIterator[asyncpg.Pool]:
    """Connection pool on the test database, with every table emptied first."""
    p = await db.create_pool(20)
    tables = [r[0] for r in await p.fetch(
        "SELECT tablename FROM pg_tables WHERE schemaname='public' "
        "AND tablename<>'schema_migrations'")]
    await p.execute("TRUNCATE " + ", ".join(f'"{t}"' for t in tables) + " RESTART IDENTITY CASCADE")
    yield p
    await p.close()


@pytest.fixture
async def mock() -> AsyncIterator[MockServer]:
    server = MockServer()
    await server.start()
    yield server
    await server.stop()


async def add_source(pool: asyncpg.Pool, kind: str = "greenhouse", token: str = "acme",
                     company: str = "Acme", host_key: str | None = None) -> int:
    cid = await pool.fetchval(
        "INSERT INTO companies(name, name_norm, origin) VALUES ($1, lower($1), 'test') "
        "RETURNING id", company)
    return int(await pool.fetchval(
        "INSERT INTO sources(company_id, kind, token, host_key, parser, discovered_via) "
        "VALUES ($1,$2,$3,$4,$2,'test') RETURNING id", cid, kind, token, host_key or token))
