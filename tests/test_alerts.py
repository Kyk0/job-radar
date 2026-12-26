"""The scoring rule on plain dicts, and the alerts table and files on a separate test database."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

from jobradar import db
from jobradar.config import ROOT
from jobradar.pipeline import alerts as A
from tests.api_db import add_job, fresh_database

NOW = datetime(2026, 1, 20, tzinfo=UTC)
PROFILE = A.Profile.model_validate({
    "name": "test", "min_score": 40, "max_age_days": 30,
    "titles": [{"points": 40, "phrases": ["data engineer"]}, {"points": 15, "phrases": ["engineer"]}],
    "skills": {"must_have": ["python"], "any_of": {"sql": 6, "web scraping": 20, "airflow": 8},
               "any_of_limit": 25},
    "excluded_title_words": ["sales"], "excluded_text": ["security clearance"],
    "countries": {"LT": 20},
    "remote": {"region_words": ["europe", "emea", "global"], "region_points": 15, "countries": ["DE"],
               "country_points": 8, "unclear_ok": True},
    "levels": {"junior": 10, "unknown": 5, "senior": 0}, "fresh": {"days": 7, "points": 5},
})


def job(**changes: Any) -> dict[str, Any]:
    return {"id": 1, "title": "Data Engineer", "skills": ["python", "sql"], "level": None, "country": "LT",
            "remote": None, "location_raw": "Vilnius", "description": "Work with data.", "dup_group": None,
            "published_at": NOW - timedelta(days=10), "first_seen_at": NOW} | changes


def points(**changes: Any) -> dict[str, int] | None:
    result = A.score_job(job(**changes), PROFILE, NOW)
    if result is None:
        return None
    assert result[0] == sum(r["points"] for r in result[1])  # the reasons explain the whole score
    return {r["rule"]: r["points"] for r in result[1]}


def test_points_are_explained() -> None:
    assert points() == {"title": 40, "location": 20, "skills": 6, "level": 5}
    assert points(published_at=NOW - timedelta(days=1), level="junior") == {
        "title": 40, "location": 20, "skills": 6, "level": 10, "fresh": 5}
    assert (points(skills=["python", "sql", "airflow", "web scraping"]) or {})["skills"] == 25  # the limit


@pytest.mark.parametrize("changes", [
    {"skills": ["sql"]}, {"skills": ["python"]}, {"level": "director"},
    {"title": "Sales Data Engineer"}, {"description": "You need a Security  Clearance."},
    {"country": "US"}, {"country": None}, {"published_at": NOW - timedelta(days=31)},
    {"published_at": None, "first_seen_at": NOW - timedelta(days=31)}, {"title": "Data Engineers' Assistant"},
])
def test_hard_rules_drop_the_job(changes: dict[str, Any]) -> None:
    assert points(**changes) is None


@pytest.mark.parametrize(("country", "location", "expected"), [
    (None, "Remote - EMEA", 15), ("DE", "Berlin or anywhere in Europe", 15), ("DE", "Berlin", 8),
    (None, "Remote", 0), (None, None, 0), (None, "Remote - Americas", None), ("US", "Global, US", None),
])
def test_remote_places(country: str | None, location: str | None, expected: int | None) -> None:
    got = points(country=country, location_raw=location, remote=True)
    assert (got and got["location"]) == expected


def test_only_the_best_copy_of_a_group() -> None:
    jobs = [job(id=1, dup_group=7), job(id=2, dup_group=7, level="junior"), job(id=3)]
    assert [x[0] for x in A.pick(jobs, PROFILE, NOW)] == [2, 3]


def test_profile_file() -> None:
    A.load_profile(ROOT / "profile.yaml")
    raw = PROFILE.model_dump()
    for bad in ({"min_scor": 1}, {"skills": {"must_have": ["pyton"]}}, {"levels": {"boss": 1}}):
        with pytest.raises(ValidationError):
            A.Profile.model_validate(raw | bad)


def test_markdown_does_not_trust_job_text() -> None:
    text = A.render_markdown(date(2026, 1, 20), "test", [{
        "title": "[x](http://evil.example) <img src=x>\n# y", "company": "A|B", "location": None, "score": 50,
        "url": "javascript:alert(1)", "published_at": None, "reasons": [{"points": 5, "why": "`a`"}]}])
    assert "<img" not in text and "](http" not in text and "javascript" not in text and "\n# y" not in text
    assert A._link("https://a.example/x> [y](z)") == "<https://a.example/x%3E%20%5By%5D(z)>"


async def test_alert_once_and_write_files(tmp_path: Path) -> None:
    profile = tmp_path / "profile.yaml"
    profile.write_text(yaml.safe_dump(PROFILE.model_dump(mode="json")))
    async with fresh_database("alerts") as dsn:
        conn = await db.connect(dsn)
        common = {"title": "Data Engineer", "skills": ["python", "sql"], "country": "LT"}
        first = await add_job(conn, **common, dup_group=5)
        await add_job(conn, **common, dup_group=5)
        await add_job(conn, **common, is_open=False)
        out = await A.run(profile, tmp_path / "alerts", dsn)
        assert out["new_alerts"] == 1
        day = (await conn.fetchval("SELECT (created_at AT TIME ZONE 'UTC')::date FROM alerts")).isoformat()
        lines = (tmp_path / "alerts" / f"{day}.jsonl").read_text().splitlines()
        assert [json.loads(x)["job_id"] for x in lines] == [first]

        # The same day again, with another copy of the alerted job: nothing new, the file stays complete.
        await add_job(conn, **common, dup_group=5)
        assert (await A.run(profile, tmp_path / "alerts", dsn))["new_alerts"] == 0
        assert (tmp_path / "alerts" / f"{day}.jsonl").read_text().splitlines() == lines

        await add_job(conn, **common)
        assert (await A.run(profile, tmp_path / "alerts", dsn))["new_alerts"] == 1
        assert (tmp_path / "alerts" / f"{day}.md").read_text().count("## Data Engineer") == 2
        assert await conn.fetchval("SELECT count(*) FROM alerts") == 2
        await conn.close()
