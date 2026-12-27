"""ParsedJob (what the site said) to a database row (cleaned and derived fields)."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any

from .. import text as T
from ..parsers.base import ParsedJob

WORKPLACE = {"remote": "remote", "hybrid": "hybrid", "onsite": "onsite", "on-site": "onsite",
             "on_site": "onsite", "fully_remote": "remote"}
MAX_DESCRIPTION = 60_000


PERIODS = [("hour", "hour"), ("day", "day"), ("bi-?week", "two weeks"), ("week", "week"),
           ("month", "month"), ("year|annual", "year"), ("one[- ]?time", "once")]


def salary_period(value: str | None) -> str | None:
    """'1 YEAR', 'per-year-salary' and 'year' are the same thing."""
    for pattern, name in PERIODS:
        if value and re.search(pattern, value, re.I):
            return name
    return _clean(value, 40)


def _clean(value: str | None, limit: int) -> str | None:
    if value is None:
        return None
    value = " ".join(value.replace("\x00", "").split())[:limit]
    return value or None


def _aware(value: datetime | None) -> datetime | None:
    """A date without a zone counts as UTC, so that it can be compared with the capture time."""
    return value.replace(tzinfo=UTC) if value and value.tzinfo is None else value


def _salary(j: ParsedJob) -> tuple[float | None, float | None]:
    lo, hi = j.salary_min, j.salary_max
    lo = lo if lo and 0 < lo < 1e10 else None
    hi = hi if hi and 0 < hi < 1e10 else None
    return (hi, lo) if lo and hi and lo > hi else (lo, hi)


def to_row(j: ParsedJob, captured_at: datetime) -> dict[str, Any] | None:
    """None if the item cannot be a job (no id, title or link)."""
    title = _clean(T.scrub_title(j.title or ""), 400)
    if not title or not j.external_id or not j.url:
        return None
    text = T.scrub_pii(T.html_to_text(j.description_html))[:MAX_DESCRIPTION]
    location = _clean(T.scrub_title(j.location_raw or ""), 400)
    workplace = WORKPLACE.get((j.workplace or "").lower()) or T.detect_workplace(title, location)
    lo, hi = _salary(j)
    currency = (j.salary_currency or "").upper()
    # A publish date after the capture is impossible. One day of slack covers time zones.
    published, updated = _aware(j.published_at), _aware(j.updated_at)
    if published and (published - captured_at).total_seconds() > 86400:
        published = None
    return {
        "external_id": str(j.external_id)[:300],
        "requisition_id": _clean(j.requisition_id, 200),
        "url": j.url[:2000],
        "title": title,
        "title_norm": T.norm_title(title),
        "location_raw": location,
        "location_norm": T.norm_location(location),
        "country": T.country_code(j.country) or T.detect_country(location),
        "remote": None if workplace is None else workplace == "remote",
        "workplace": workplace,
        "level": T.detect_level(title),
        "department": _clean(T.scrub_title(j.department or ""), 300),
        "employment_type": _clean(j.employment_type, 100),
        "salary_min": lo,
        "salary_max": hi,
        "salary_currency": currency if (lo or hi) and len(currency) == 3 else None,
        "salary_period": salary_period(j.salary_period) if (lo or hi) else None,
        "skills": T.detect_skills(title + "\n" + text),
        "description": text or None,
        "desc_hash": T.desc_hash(text),
        "simhash": T.simhash(text),
        "published_at": published.isoformat() if published else None,
        "source_updated_at": updated.isoformat() if updated else None,
    }
