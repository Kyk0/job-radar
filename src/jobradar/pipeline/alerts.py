"""Alerts: open jobs that match profile.yaml. Run: python -m jobradar.pipeline.alerts

Hard rules drop a job; the other rules add points, and each point is saved with its reason. A job is
alerted once per profile. A duplicate of a job that was already alerted is not alerted again.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import re
from collections.abc import Iterable, Mapping
from datetime import UTC, date, datetime
from functools import cached_property
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import quote, urlsplit

import asyncpg
import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator

from .. import db
from ..config import ROOT, VAR, settings
from ..text import LEVELS, SKILLS, fold, norm_title

log = logging.getLogger("jobradar.alerts")
LEVEL_NAMES = {name for name, _ in LEVELS} | {"unknown"}
Points = Annotated[int, Field(ge=0, le=100)]
Country = Annotated[str, Field(pattern="^[A-Z]{2}$")]


# ---- profile.yaml ------------------------------------------------------------------------------------

class Strict(BaseModel):
    """A misspelled key in the file must be an error, not a rule that silently does nothing."""

    model_config = ConfigDict(extra="forbid", frozen=True)


class TitleGroup(Strict):
    points: Points
    phrases: list[str]


class Skills(Strict):
    must_have: list[str] = []
    any_of: dict[str, Points] = {}
    any_of_limit: Points = 30

    @field_validator("must_have", "any_of")
    @classmethod
    def known(cls, value: Iterable[str]) -> Iterable[str]:
        if unknown := sorted(set(value) - set(SKILLS)):
            raise ValueError(f"unknown skills {unknown}; known are: {', '.join(sorted(SKILLS))}")
        return value


class Remote(Strict):
    region_words: list[str] = []
    region_points: Points = 0
    countries: list[Country] = []
    country_points: Points = 0
    unclear_ok: bool = False
    unclear_points: Points = 0


class Fresh(Strict):
    days: int = 7
    points: Points = 0


class Profile(Strict):
    name: Annotated[str, Field(min_length=1, max_length=100)]
    min_score: Annotated[int, Field(ge=0)]
    max_age_days: Annotated[int, Field(ge=1)]
    titles: list[TitleGroup]
    skills: Skills
    excluded_title_words: list[str] = []
    excluded_text: list[str] = []
    countries: dict[Country, Points] = {}
    remote: Remote = Remote()
    levels: dict[str, Points]
    fresh: Fresh = Fresh()

    @field_validator("levels")
    @classmethod
    def known_levels(cls, value: dict[str, int]) -> dict[str, int]:
        if unknown := sorted(set(value) - LEVEL_NAMES):
            raise ValueError(f"unknown levels {unknown}; known are: {', '.join(sorted(LEVEL_NAMES))}")
        return value

    @cached_property
    def text_ban(self) -> re.Pattern[str] | None:
        words = [_phrase(fold(w)) for w in self.excluded_text]
        return re.compile("|".join(words)) if words else None


def load_profile(path: Path) -> Profile:
    return Profile.model_validate(yaml.safe_load(path.read_text()))


def _phrase(text: str) -> str:
    return rf"(?<!\w){re.escape(text)}(?!\w)"


def _find(phrases: Iterable[str], normalized: str) -> str | None:
    """The first phrase that stands in the text as whole words."""
    return next((p for p in phrases if re.search(_phrase(norm_title(p)), normalized)), None)


# ---- the rule ----------------------------------------------------------------------------------------

Reason = dict[str, Any]


def _reason(rule: str, points: int, why: str) -> Reason:
    return {"rule": rule, "points": points, "why": why}


def _place(job: Mapping[str, Any], p: Profile) -> Reason | None:
    country, where = job["country"], job["location_raw"] or "no location"
    if country in p.countries:
        return _reason("location", p.countries[country], f"in a country you chose: {where}")
    if not job["remote"]:
        return None
    if word := _find(p.remote.region_words, norm_title(job["location_raw"] or "")):
        # "Remote - EMEA (Spain)" has a country too; a country outside Europe wins over "global".
        if country is None or country in p.remote.countries:
            return _reason("location", p.remote.region_points, f"remote, region “{word}”: {where}")
    if country in p.remote.countries:
        return _reason("location", p.remote.country_points,
                       f"remote in Europe, but listed for one country, may require living there: {where}")
    if country is None and p.remote.unclear_ok and _only_remote(job["location_raw"]):
        return _reason("location", p.remote.unclear_points, "remote, but the region is not stated: check it")
    return None


def _only_remote(location: str | None) -> bool:
    """True for 'Remote' or nothing; 'Remote - Americas' names a place that we do not want."""
    return not re.sub(r"\b(?:fully|100|remote|wfh|work from home|home ?office)\b|\W", " ",
                      fold(location or "")).strip()


def score_job(job: Mapping[str, Any], p: Profile, now: datetime) -> tuple[int, list[Reason]] | None:
    """Points and reasons, or None if a MUST rule fails or the score is too low."""
    title, skills = norm_title(job["title"]), set(job["skills"])
    level = job["level"] or "unknown"
    age = (now - (job["published_at"] or job["first_seen_at"])).days
    wanted = {s: n for s, n in p.skills.any_of.items() if s in skills}
    if (age > p.max_age_days or level not in p.levels or not skills.issuperset(p.skills.must_have)
            or (p.skills.any_of and not wanted) or _find(p.excluded_title_words, title)):
        return None
    place = _place(job, p)
    if place is None or (p.text_ban and p.text_ban.search(fold(job["description"] or ""))):
        return None
    reasons = [place]
    hits = [(g.points, phrase) for g in p.titles if (phrase := _find(g.phrases, title))]
    if hits:
        points, phrase = max(hits)
        reasons.append(_reason("title", points, f"title contains “{phrase}”"))
    if wanted:
        names = ", ".join(sorted(wanted, key=lambda s: -wanted[s]))
        reasons.append(_reason("skills", min(sum(wanted.values()), p.skills.any_of_limit),
                               f"asks for {', '.join([*p.skills.must_have, names])}"))
    if p.levels[level]:
        reasons.append(_reason("level", p.levels[level],
                               "no level in the title" if level == "unknown" else f"level: {level}"))
    if p.fresh.points and job["published_at"] and age <= p.fresh.days:
        reasons.append(_reason("fresh", p.fresh.points, f"published in the last {p.fresh.days} days"))
    reasons = sorted((r for r in reasons if r["points"] or r["rule"] == "location"),
                     key=lambda r: -r["points"])
    total = sum(r["points"] for r in reasons)
    return (total, reasons) if total >= p.min_score else None


# ---- database ----------------------------------------------------------------------------------------

async def _candidates(conn: asyncpg.Connection, p: Profile) -> list[asyncpg.Record]:
    """SQL applies the rules an index can help with, and leaves out jobs and duplicate groups that were
    alerted before. score_job checks everything again, so this is only a filter for speed."""
    rows: list[asyncpg.Record] = await conn.fetch(
        """
        SELECT j.id, j.title, j.country, j.remote, j.location_raw, j.level, j.skills, j.description,
               j.published_at, j.first_seen_at, j.dup_group
        FROM jobs j
        WHERE j.is_open AND j.skills @> $2::text[] AND (j.country = ANY($3::bpchar[]) OR j.remote)
          AND coalesce(j.published_at, j.first_seen_at) > now() - make_interval(days => $4)
          AND NOT EXISTS (SELECT 1 FROM alerts a WHERE a.job_id=j.id AND a.profile=$1)
          AND (j.dup_group IS NULL OR j.dup_group NOT IN (
            SELECT o.dup_group FROM alerts a JOIN jobs o ON o.id=a.job_id
            WHERE a.profile=$1 AND o.dup_group IS NOT NULL))
        """, p.name, p.skills.must_have, list(p.countries), p.max_age_days + 1)
    return rows


def pick(jobs: Iterable[Mapping[str, Any]], p: Profile, now: datetime) -> list[tuple[int, int, list[Reason]]]:
    """(job id, score, reasons), best first, with only the best job of every duplicate group."""
    found = [(job, *result) for job in jobs if (result := score_job(job, p, now))]
    found.sort(key=lambda x: (-x[1], x[0]["id"]))
    out, groups = [], set()
    for job, score, reasons in found:
        group = job["dup_group"]
        if group is None or group not in groups:
            groups.add(group)
            out.append((job["id"], score, reasons))
    return out


async def create_alerts(conn: asyncpg.Connection, p: Profile, now: datetime | None = None) -> list[int]:
    """Insert the new alerts and return their job ids."""
    async with conn.transaction():
        # Two runs at once could each alert a different copy of the same job.
        await conn.execute("SELECT pg_advisory_xact_lock(727030)")
        best = pick(await _candidates(conn, p), p, now or datetime.now(UTC))
        rows = await conn.fetch(
            """
            INSERT INTO alerts(job_id, profile, score, reasons)
            SELECT x.job_id, $1, x.score, x.reasons::jsonb
            FROM unnest($2::bigint[], $3::real[], $4::text[]) AS x(job_id, score, reasons)
            ON CONFLICT DO NOTHING RETURNING job_id
            """, p.name, [b[0] for b in best], [b[1] for b in best], [json.dumps(b[2]) for b in best])
    return [r["job_id"] for r in rows]


# ---- files -------------------------------------------------------------------------------------------

def _md(text: str | None) -> str:
    """Job text comes from other sites: it must not be able to add links, images or HTML."""
    text = " ".join((text or "").split())
    text = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return re.sub(r"([\\`*_\[\]()#|!~])", r"\\\1", text)


def _link(url: str) -> str:
    if urlsplit(url).scheme not in ("http", "https"):
        return "no link"
    return f"<{quote(url, safe=':/?#@!$&*+,;=%~.-_()')}>"


def render_markdown(day: date, profile: str, rows: list[dict[str, Any]]) -> str:
    noun = "job" if len(rows) == 1 else "jobs"
    out = [f"# Job alerts {day.isoformat()}", "",
           f"Profile `{profile}`: {len(rows)} new {noun} on this day (UTC).", ""]
    for r in rows:
        posted = f"published {r['published_at'][:10]}" if r["published_at"] else "no publish date"
        place = _md(r["location"]) or "no location"
        out += [f"## {_md(r['title'])}", "",
                f"{_md(r['company'])}, {place}, {posted}. Score {r['score']}.", "", _link(r["url"]), ""]
        out += [f"- +{x['points']} {_md(x['why'])}" for x in r["reasons"]] + [""]
    return "\n".join(out)


def _write(path: Path, text: str) -> None:
    """Readers see the old file or the new file, never half of one."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text)
    os.replace(tmp, path)


async def write_files(conn: asyncpg.Connection, p: Profile, folder: Path, day: date) -> int:
    """All alerts created on `day`, read back from the table. So a second run on the same day, or a run
    after a crash between insert and write, gives a complete file without repeats."""
    rows = await conn.fetch(
        """
        SELECT a.job_id, a.score, a.reasons, a.created_at, j.title, c.name AS company,
               j.location_raw AS location, j.country, j.workplace, j.level, j.skills, j.published_at, j.url
        FROM alerts a JOIN jobs j ON j.id=a.job_id JOIN sources s ON s.id=j.source_id
        JOIN companies c ON c.id=s.company_id
        WHERE a.profile=$1 AND (a.created_at AT TIME ZONE 'UTC')::date=$2
        ORDER BY a.score DESC, a.job_id
        """, p.name, day)
    items = [dict(r) | {"score": int(r["score"]), "created_at": r["created_at"].isoformat(),
                        "published_at": r["published_at"] and r["published_at"].isoformat()} for r in rows]
    _write(folder / f"{day.isoformat()}.jsonl",
           "".join(json.dumps(i, ensure_ascii=False) + "\n" for i in items))
    _write(folder / f"{day.isoformat()}.md", render_markdown(day, p.name, items))
    return len(items)


async def run(profile_path: Path = ROOT / "profile.yaml", folder: Path = VAR / "alerts",
              dsn: str | None = None) -> dict[str, Any]:
    p = load_profile(profile_path)
    conn = await db.connect(dsn or settings.dsn)
    try:
        # The table's own clock decides the day, so an alert made at midnight lands in the right file.
        new = await create_alerts(conn, p)
        days = {r["d"] for r in await conn.fetch(
            "SELECT DISTINCT (created_at AT TIME ZONE 'UTC')::date AS d FROM alerts "
            "WHERE profile=$1 AND job_id = ANY($2::bigint[])", p.name, new)} | {datetime.now(UTC).date()}
        in_files = {d.isoformat(): await write_files(conn, p, folder, d) for d in sorted(days)}
    finally:
        await conn.close()
    return {"profile": p.name, "new_alerts": len(new), "alerts_in_files": in_files}


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    a = argparse.ArgumentParser(prog="python -m jobradar.pipeline.alerts")
    a.add_argument("--profile", type=Path, default=ROOT / "profile.yaml")
    a.add_argument("--dry-run", action="store_true", help="print the best matches, save nothing")
    args = a.parse_args()
    if args.dry_run:
        asyncio.run(_dry_run(args.profile))
    else:
        print(json.dumps(asyncio.run(run(args.profile))))


async def _dry_run(path: Path) -> None:
    p = load_profile(path)
    conn = await db.connect()
    try:
        jobs = {r["id"]: r for r in await _candidates(conn, p)}
    finally:
        await conn.close()
    best = pick(jobs.values(), p, datetime.now(UTC))
    for job_id, score, reasons in best:
        print(score, jobs[job_id]["title"], "|", jobs[job_id]["location_raw"], "|",
              "; ".join(f"+{r['points']} {r['rule']}" for r in reasons))
    print(f"{len(best)} matches from {len(jobs)} candidates")


if __name__ == "__main__":
    main()
