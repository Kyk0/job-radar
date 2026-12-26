"""The contract of every parser: bytes in, ParseResult out. No network and no database here,
so any saved response can be parsed again at any time."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from dateutil import parser as dateparser


@dataclass
class ParsedJob:
    external_id: str                    # stable id inside the source
    url: str
    title: str
    location_raw: str | None = None
    description_html: str | None = None  # HTML or plain text
    country: str | None = None           # only if the site states it; otherwise derived
    workplace: str | None = None         # remote, hybrid, onsite
    department: str | None = None
    employment_type: str | None = None
    requisition_id: str | None = None
    salary_min: float | None = None
    salary_max: float | None = None
    salary_currency: str | None = None
    salary_period: str | None = None
    published_at: datetime | None = None
    updated_at: datetime | None = None


@dataclass
class ParseContext:
    url: str
    page_type: str                       # feed, listing, detail
    token: str
    captured_at: datetime
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass
class ParseResult:
    jobs: list[ParsedJob]
    complete: bool = True                # does this page hold ALL open jobs of the source?
    next_urls: list[tuple[str, str]] = field(default_factory=list)  # (url, page_type) to fetch
    company_name: str | None = None
    expected_count: int | None = None    # number of jobs the page itself claims, if shown


class ParseError(ValueError):
    """The response is not what the parser expects. Stored as an error, never as 'no jobs'."""


Parser = Callable[[bytes, ParseContext], ParseResult]


def parse_date(value: Any) -> datetime | None:
    """ISO text, RSS dates, or epoch milliseconds. Impossible dates become NULL."""
    if value in (None, ""):
        return None
    try:
        if isinstance(value, (int, float)):
            out = datetime.fromtimestamp(value / 1000 if value > 1e11 else value, UTC)
        else:
            out = dateparser.parse(str(value))
    except (ValueError, OverflowError, OSError):
        return None
    if out.tzinfo is None:
        out = out.replace(tzinfo=UTC)
    return out if 1995 < out.year < 2100 else None


def number(value: Any) -> float | None:
    try:
        return float(value) if value not in (None, "") else None
    except (TypeError, ValueError):
        return None
