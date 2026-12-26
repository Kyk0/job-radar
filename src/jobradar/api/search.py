"""Search queries. Values always go through $n parameters; only fixed SQL text is put together here."""

from __future__ import annotations

import base64
import binascii
import json
import re
from datetime import UTC, datetime
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

import asyncpg
from pydantic import BaseModel, BeforeValidator, Field

from ..text import SKILLS

Level = Literal["intern", "junior", "mid", "senior", "lead", "manager", "director", "executive", "unknown"]
Workplace = Literal["remote", "hybrid", "onsite", "unknown"]

COUNT_CAP = 5000  # above this the total is reported as "at least"
CANDIDATES = 400  # relevance ranks the newest title hits and the newest text hits, this many of each
POSTED = "coalesce({a}.published_at, '-infinity'::timestamptz)"
# PostgreSQL's text parser drops the symbols of these names, so they are looked up as skills.
SYMBOL_SKILLS = {name for name in SKILLS if re.search(r"[+#]|^\.", name)}


def _blank_to_none(value: Any) -> Any:
    """An untouched form field arrives as an empty string."""
    return None if isinstance(value, str) and not value.strip() else value


def _drop_blanks(value: Any) -> Any:
    return [v for v in value if v != ""] if isinstance(value, list) else value


# The limits sit inside the union, so that None passes them.
Blank = BeforeValidator(_blank_to_none)


class SearchParams(BaseModel):
    q: Annotated[Annotated[str, Field(max_length=200)] | None, Blank,
                 Field(description='Words, "exact phrase", -excluded')] = None
    company: Annotated[Annotated[str, Field(max_length=100)] | None, Blank,
                       Field(description="Part of the company name")] = None
    country: Annotated[list[Annotated[str, Field(pattern="^[A-Za-z]{2}$")]], BeforeValidator(_drop_blanks),
                       Field(max_length=60, description="ISO codes; any of them")] = []
    remote: Annotated[bool | None, Blank] = None
    workplace: Annotated[list[Workplace], BeforeValidator(_drop_blanks), Field(max_length=4)] = []
    level: Annotated[list[Level], BeforeValidator(_drop_blanks), Field(max_length=9)] = []
    skills: Annotated[list[Annotated[str, Field(max_length=40)]], BeforeValidator(_drop_blanks),
                      Field(max_length=20, description="The job must have all of them")] = []
    posted_within_days: Annotated[Annotated[int, Field(ge=1, le=3650)] | None, Blank,
                                  Field(description="Jobs without a publish date are left out")] = None
    alerted: Annotated[bool, Field(description="Only jobs that matched profile.yaml")] = False
    include_duplicates: bool = False
    include_closed: bool = False
    sort: Annotated[Literal["date", "relevance"] | None, Blank, Field(
        description="Default: relevance if q is given, else date")] = None
    cursor: Annotated[Annotated[str, Field(max_length=200)] | None, Blank,
                      Field(description="next_cursor of the previous page")] = None
    limit: Annotated[int, Field(ge=1, le=100)] = 50

    @property
    def order(self) -> str:
        return (self.sort or "relevance") if self.q else "date"


class BadCursor(ValueError):
    pass


def encode_cursor(value: list[Any]) -> str:
    return base64.urlsafe_b64encode(json.dumps(value).encode()).decode().rstrip("=")


def decode_cursor(text: str, order: str) -> tuple[datetime | None, int]:
    """date: [publish date or null, id]; relevance: [offset]."""
    try:
        value = json.loads(base64.urlsafe_b64decode(text + "=" * (-len(text) % 4)))
        if order == "relevance":
            (offset,) = value
            if type(offset) is int and 0 <= offset <= 2 * CANDIDATES:
                return None, offset
        else:
            posted, job_id = value
            if type(job_id) is int and 0 < job_id < 2**63:
                when = None if posted is None else datetime.fromisoformat(posted)
                if when is None or when.tzinfo:
                    return when, job_id
    except (ValueError, TypeError, binascii.Error):
        pass
    raise BadCursor("cursor is not valid for this search")


def safe_url(url: str | None) -> str | None:
    """Job links come from other sites: only plain web links may become an href."""
    try:
        parts = urlsplit(url or "")
    except ValueError:
        return None
    return url if parts.scheme in ("http", "https") and parts.netloc else None


def split_terms(q: str) -> list[tuple[bool, str]]:
    """'"data engineer" python -java' -> [(True, '"data engineer"'), (True, 'python'), (False, 'java')]"""
    out = []
    for minus, phrase, word in re.findall(r'(-?)(?:"([^"]*)"|([^\s"]+))', q.replace("\x00", " ")):
        text = f'"{phrase}"' if phrase else word
        if text.strip('-" '):
            out.append((not minus, text))
    return out


async def build_tsquery(conn: asyncpg.Connection, terms: list[tuple[bool, str]]) -> str | None:
    """Titles are indexed as written and descriptions with English stems, so every word is searched in
    both forms. English stop words are dropped unless nothing else is left ("IT")."""
    if not terms:
        return None
    text: str | None = await conn.fetchval(
        """
        WITH t AS (
          SELECT ok, websearch_to_tsquery('simple', w) AS s, websearch_to_tsquery('english', w) AS e
          FROM unnest($1::bool[], $2::text[]) AS u(ok, w)),
        u AS (
          SELECT CASE WHEN ok THEN s || e ELSE !!(s || e) END AS tq
          FROM t WHERE numnode(s) > 0
            AND (numnode(e) > 0 OR NOT EXISTS (SELECT 1 FROM t WHERE ok AND numnode(e) > 0)))
        SELECT string_agg('(' || tq::text || ')', ' & ') FROM u
        """, [t[0] for t in terms], [t[1] for t in terms])
    return text


class Filters:
    """WHERE conditions that can be written for any table alias with the same parameters."""

    def __init__(self) -> None:
        self.args: list[Any] = []
        self.parts: list[str] = []
        self.tsquery: str | None = None  # placeholder of the text query

    def add(self, value: Any) -> str:
        self.args.append(value)
        return f"${len(self.args)}"

    def sql(self, alias: str) -> str:
        return " AND ".join(p.replace("{a}", alias) for p in self.parts) or "true"


async def build_filters(conn: asyncpg.Connection, p: SearchParams) -> Filters:
    f = Filters()
    if not p.include_closed:
        f.parts.append("{a}.is_open")
    if p.country:
        f.parts.append(f"{{a}}.country = ANY({f.add([c.upper() for c in p.country])}::bpchar[])")
    if p.remote is not None:
        f.parts.append("{a}.remote" if p.remote else "{a}.remote IS NOT TRUE")
    for column, values in (("workplace", p.workplace), ("level", p.level)):
        if values:
            known = f"{{a}}.{column} = ANY({f.add([v for v in values if v != 'unknown'])}::text[])"
            f.parts.append(f"({known} OR {{a}}.{column} IS NULL)" if "unknown" in values else known)
    terms = split_terms(p.q or "")
    skills = {s.lower() for s in p.skills}
    skills |= {t.lower() for ok, t in terms if ok and t.lower() in SYMBOL_SKILLS}
    if skills:
        f.parts.append(f"{{a}}.skills @> {f.add(sorted(skills))}::text[]")
    if p.posted_within_days:
        # The -infinity key makes this one index range; jobs without a date never match.
        f.parts.append(f"{POSTED} >= now() - make_interval(days => {f.add(p.posted_within_days)})")
    if p.company:
        # Looked up first: with the real ids the planner knows how many jobs to expect.
        like = "%" + re.sub(r"([\\%_])", r"\\\1", p.company.replace("\x00", "").strip()) + "%"
        ids = await conn.fetchval(
            "SELECT coalesce(array_agg(s.id), '{}') FROM sources s JOIN companies c ON c.id=s.company_id "
            "WHERE c.name ILIKE $1", like)
        f.parts.append(f"{{a}}.source_id = ANY({f.add(ids)}::bigint[])")
    if p.alerted:
        f.parts.append("{a}.id IN (SELECT job_id FROM alerts)")
    tsquery = await build_tsquery(conn, [t for t in terms if t[1].lower() not in SYMBOL_SKILLS])
    if tsquery:
        f.tsquery = f.add(tsquery) + "::text::tsquery"
        f.parts.append(f"{{a}}.tsv @@ {f.tsquery}")
    elif p.q and not skills:
        f.parts.append("false")  # only punctuation: nothing to search for
    return f


def _not_a_copy(f: Filters) -> str:
    """Show one job per duplicate group: the newest one *that passes the filters*. If the newest copy is
    in Berlin and the filter says Vilnius, the Vilnius copy must still be found.

    The OR keeps this a per-row index lookup; as a plain NOT EXISTS it may become a full hash join."""
    return (f"(j.dup_group IS NULL OR NOT EXISTS (SELECT 1 FROM jobs d WHERE d.dup_group = j.dup_group "
            f"AND ({POSTED.format(a='d')}, d.id) > ({POSTED.format(a='j')}, j.id) AND {f.sql('d')}))")


COLUMNS = """j.id, j.title, c.name AS company, j.location_raw AS location, j.country, j.remote, j.workplace,
  j.level, j.skills, j.published_at, j.first_seen_at, j.last_seen_at, j.is_open, j.url, j.dup_group,
  s.kind AS source_kind"""
JOINS = "JOIN sources s ON s.id=j.source_id JOIN companies c ON c.id=s.company_id"


def _item(row: asyncpg.Record) -> dict[str, Any]:
    item = dict(row)
    item["url"] = safe_url(item["url"])
    return item


async def search(conn: asyncpg.Connection, p: SearchParams) -> dict[str, Any]:
    f = await build_filters(conn, p)
    order = p.order if f.tsquery else "date"
    total, capped = await _total(conn, f, p.include_duplicates)
    fetch = _by_relevance if order == "relevance" else _by_date
    rows, next_cursor = await fetch(conn, f, p)
    return {"total": total, "total_is_capped": capped, "sort": order, "next_cursor": next_cursor,
            "jobs": [_item(r) for r in rows]}


async def _total(conn: asyncpg.Connection, f: Filters, duplicates: bool) -> tuple[int, bool]:
    async with conn.transaction():
        if f.tsquery:
            # The planner does not know that testing a tsvector means reading it from TOAST, so it likes
            # to scan the table until it has enough hits. The GIN index answers without reading any.
            await conn.execute("SET LOCAL enable_seqscan=off; SET LOCAL enable_indexscan=off")
        row = await conn.fetchrow(
            f"SELECT count(*) AS n, count(DISTINCT g) AS groups FROM ("
            f"SELECT coalesce(j.dup_group, -j.id) AS g FROM jobs j WHERE {f.sql('j')} "
            f"LIMIT {COUNT_CAP + 1}) x", *f.args)
    capped = row["n"] > COUNT_CAP
    return min(row["n"] if duplicates else row["groups"], COUNT_CAP), capped


async def _by_date(conn: asyncpg.Connection, f: Filters, p: SearchParams) -> tuple[list[Any], str | None]:
    where = [f.sql("j")]
    if not p.include_duplicates:
        where.append(_not_a_copy(f))
    args = list(f.args)
    if p.cursor:
        when, job_id = decode_cursor(p.cursor, "date")
        args += [when, job_id]
        n = len(args)
        where.append(f"({POSTED.format(a='j')}, j.id) < "
                     f"(coalesce(${n - 1}::timestamptz, '-infinity'::timestamptz), ${n}::bigint)")
    key = POSTED.format(a="j")
    rows = await conn.fetch(
        f"SELECT {COLUMNS} FROM (SELECT * FROM jobs j WHERE {' AND '.join(where)} "
        f"ORDER BY {key} DESC, j.id DESC LIMIT {p.limit + 1}) j {JOINS} "
        f"ORDER BY {key} DESC, j.id DESC", *args)
    if len(rows) <= p.limit:
        return rows, None
    last = rows[p.limit - 1]
    posted = last["published_at"]
    return rows[:p.limit], encode_cursor([posted and posted.astimezone(UTC).isoformat(), last["id"]])


async def _by_relevance(conn: asyncpg.Connection, f: Filters,
                        p: SearchParams) -> tuple[list[Any], str | None]:
    """Ranking needs the full tsvector of a row, too slow for a word with 50,000 hits. So take the newest
    hits in the title and the newest hits anywhere, and rank only those: title hits first, then by
    text rank, halved for a job that is 60 days old (unknown age counts as a year)."""
    offset = decode_cursor(p.cursor, "relevance")[1] if p.cursor else 0
    where = f.sql("j") + ("" if p.include_duplicates else " AND " + _not_a_copy(f))
    newest = f"ORDER BY {POSTED.format(a='j')} DESC, j.id DESC LIMIT {CANDIDATES}"
    title = f"to_tsvector('simple', j.title) @@ {f.tsquery}"
    rows = await conn.fetch(
        f"""
        WITH hits AS MATERIALIZED (
          (SELECT j.id, true AS in_title FROM jobs j WHERE {title} AND {where} {newest})
          UNION ALL
          (SELECT j.id, {title} FROM jobs j WHERE {where} {newest})),
        best AS (
          SELECT j.id, h.in_title, ts_rank(j.tsv, {f.tsquery})
            / (1 + greatest(coalesce(extract(epoch FROM now() - j.published_at) / 86400, 365), 0) / 60)
            AS rank
          FROM (SELECT DISTINCT id, in_title FROM hits) h JOIN jobs j USING (id))
        SELECT {COLUMNS} FROM best b JOIN jobs j ON j.id=b.id {JOINS}
        ORDER BY b.in_title DESC, b.rank DESC, {POSTED.format(a='j')} DESC, j.id DESC
        OFFSET {offset} LIMIT {p.limit + 1}
        """, *f.args)
    more = len(rows) > p.limit
    return rows[:p.limit], encode_cursor([offset + p.limit]) if more else None


async def job_detail(conn: asyncpg.Connection, job_id: int) -> dict[str, Any] | None:
    row = await conn.fetchrow(
        f"SELECT {COLUMNS}, j.department, j.employment_type, j.salary_min, j.salary_max, j.salary_currency, "
        f"j.salary_period, j.description, j.closed_at, j.seen_live FROM jobs j {JOINS} WHERE j.id=$1", job_id)
    if row is None:
        return None
    job = _item(row)
    copies = await conn.fetch(
        f"SELECT {COLUMNS} FROM jobs j {JOINS} WHERE j.dup_group=$1 AND j.id<>$2 AND j.is_open "
        f"ORDER BY j.id LIMIT 20", job["dup_group"], job_id) if job["dup_group"] else []
    job["duplicates"] = [
        {k: v for k, v in _item(r).items() if k in ("id", "title", "company", "location", "url")}
        for r in copies]
    job["alerts"] = [dict(r) for r in await conn.fetch(
        "SELECT profile, score, reasons, created_at FROM alerts WHERE job_id=$1 ORDER BY id", job_id)]
    return job


# ---- numbers for the whole collection --------------------------------------------------------------

async def facets(conn: asyncpg.Connection) -> dict[str, Any]:
    """Open jobs per filter value. A duplicate group counts once per value, as in the results."""
    out: dict[str, Any] = {}
    for name, column in (("countries", "country"), ("workplaces", "coalesce(workplace,'unknown')"),
                         ("levels", "coalesce(level,'unknown')"), ("skills", "unnest(skills)")):
        rows = await conn.fetch(
            f"SELECT v, count(DISTINCT g)::int AS n FROM (SELECT {column} AS v, coalesce(dup_group,-id) AS g "
            f"FROM jobs WHERE is_open) x WHERE v IS NOT NULL GROUP BY v ORDER BY n DESC, v")
        out[name] = [{"value": r["v"], "count": r["n"]} for r in rows]
    return out


async def stats(conn: asyncpg.Connection) -> dict[str, Any]:
    row = await conn.fetchrow(
        """
        SELECT count(*) FILTER (WHERE is_open) AS open_jobs,
               count(DISTINCT coalesce(dup_group,-j.id)) FILTER (WHERE is_open)
                 AS open_jobs_without_duplicates,
               count(*) AS all_jobs,
               count(DISTINCT s.company_id) FILTER (WHERE is_open) AS companies_with_open_jobs,
               count(DISTINCT j.source_id) FILTER (WHERE is_open) AS sources_with_open_jobs,
               max(j.last_seen_at) FILTER (WHERE seen_live) AS last_collected_at
        FROM jobs j JOIN sources s ON s.id=j.source_id
        """)
    run = await conn.fetchrow("SELECT run_key, status, started_at, finished_at FROM runs WHERE kind='live' "
                              "ORDER BY started_at DESC LIMIT 1")
    kinds = await conn.fetch("SELECT s.kind, count(*)::int AS n FROM jobs j "
                             "JOIN sources s ON s.id=j.source_id WHERE j.is_open GROUP BY 1 ORDER BY 2 DESC")
    return dict(row) | {
        "open_jobs_by_source_kind": {r["kind"]: r["n"] for r in kinds},
        "alerts": await conn.fetchval("SELECT count(*) FROM alerts"),
        "last_live_run": dict(run) if run else None,
        "computed_at": datetime.now(UTC),
    }
