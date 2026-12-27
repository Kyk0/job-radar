"""Old raw bodies go, shared and archived ones stay."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from jobradar import rawstore
from jobradar.pipeline import cleanup

from .conftest import add_source


async def test_only_old_live_bodies_are_deleted(pool: Any, tmp_path: Path,
                                                monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rawstore, "RAW", tmp_path)
    monkeypatch.setattr(cleanup, "VAR", tmp_path)
    source = await add_source(pool)
    shas = {n: rawstore.save(n.encode()) for n in ("old", "shared", "new", "archive")}
    for name, origin, age in [("old", "live", 9), ("shared", "live", 9), ("shared", "live", 1),
                              ("new", "live", 1), ("archive", "archive", 90)]:
        await pool.execute(
            "INSERT INTO captures(source_id, origin, page_type, url, captured_at, sha256, bytes, parse_status) "
            "VALUES ($1,$2,'feed','http://x',now()-make_interval(days=>$3),$4,1,'ok')",
            source, origin, age, shas[name])
    out = await cleanup.cleanup(pool, 7)
    assert out["deleted_files"] == 1
    assert {n for n, s in shas.items() if rawstore.raw_path(s).exists()} == {"shared", "new", "archive"}


def test_a_date_without_a_zone_is_utc() -> None:
    from datetime import UTC, datetime

    from jobradar.parsers.base import ParsedJob
    from jobradar.pipeline.normalize import to_row

    row = to_row(ParsedJob("1", "https://x/1", "Cook", published_at=datetime(2026, 12, 1)),
                 datetime(2026, 12, 27, tzinfo=UTC))
    assert row and row["published_at"] == "2026-12-01T00:00:00+00:00"
