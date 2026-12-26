"""Parsers for archived career pages.

The live feeds are JSON or XML, but web archives mostly hold the HTML pages that people open. Every
parser here returns the same external_id as the live feed of that platform, so an archived copy and
a live copy of one job become one row in `jobs`.

`complete` is the important flag: it is true only if the page itself proves that it shows every open
job (no second page, no cut-off body). Only such a page may later say "this job was not there".
"""

from __future__ import annotations

import html
import json
import re
from typing import Any
from urllib.parse import urlsplit

from selectolax.lexbor import LexborHTMLParser as HTMLParser
from selectolax.lexbor import LexborNode as Node

from ..parsers.base import (
    ParseContext,
    ParsedJob,
    ParseError,
    Parser,
    ParseResult,
    number,
    parse_date,
)

VERSION = "archive-2"


def _join(*parts: Any) -> str | None:
    out = ", ".join(dict.fromkeys(str(p).strip() for p in parts if p and str(p).strip()))
    return out or None


def _text(node: Node | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def _embedded_json(body: bytes, variable: str) -> Any:
    """The object assigned to a JavaScript variable inside a <script>."""
    text = body.decode("utf-8", "replace")
    match = re.search(rf"window\.{re.escape(variable)}\s*=\s*", text)
    if not match:
        raise ParseError(f"no {variable} on the page")
    try:
        return json.JSONDecoder().raw_decode(text, match.end())[0]
    except ValueError as e:
        raise ParseError(f"broken {variable}: {e}") from e


def _whole(ctx: ParseContext) -> bool:
    """False if the archive itself cut the page off."""
    return not ctx.meta.get("truncated")


# ---- Greenhouse: job-boards.greenhouse.io, a Remix app that ships its data as JSON ---------------


def _route(body: bytes, key: str) -> dict[str, Any]:
    data = _embedded_json(body, "__remixContext")
    for route in ((data.get("state") or {}).get("loaderData") or {}).values():
        if isinstance(route, dict) and route.get(key):
            return route
    raise ParseError(f"no {key} in the page data")


def greenhouse(body: bytes, ctx: ParseContext) -> ParseResult:
    if ctx.page_type == "detail":
        return _greenhouse_detail(body, ctx)
    route = _route(body, "jobPosts")
    posts = route["jobPosts"]
    featured = (route.get("featuredPosts") or {}).get("data") or []
    jobs = {}
    for j in [*posts["data"], *featured]:
        jobs[str(j["id"])] = ParsedJob(
            external_id=str(j["id"]), url=j["absolute_url"], title=j["title"],
            location_raw=j.get("location"),
            # Pages until spring 2026 carry the full text, later ones do not.
            description_html=html.unescape(j.get("content") or "") or None,
            department=(j.get("department") or {}).get("name"),
            requisition_id=str(j["internal_job_id"]) if j.get("internal_job_id") else None,
            published_at=parse_date(j.get("published_at")),
            updated_at=parse_date(j.get("updated_at")),
        )
    filtered = any(route.get(k) for k in ("departmentIds", "officeIds", "customFieldFilters"))
    total = posts.get("total")
    complete = (_whole(ctx) and not filtered and posts.get("page") == 1
                and total == len(posts["data"]) and posts.get("total_pages") in (0, 1))
    return ParseResult(list(jobs.values()), complete=complete, expected_count=total,
                       company_name=(route.get("board") or {}).get("name"))


def _greenhouse_detail(body: bytes, ctx: ParseContext) -> ParseResult:
    j = _route(body, "jobPost")["jobPost"]
    match = re.search(r"/jobs/(\d+)", ctx.url)
    if not match:
        raise ParseError("no job id in the address")
    # The live feed returns these three parts as one text.
    text = "".join(j.get(k) or "" for k in ("introduction", "content", "conclusion"))
    job = ParsedJob(
        external_id=match[1], url=j.get("public_url") or ctx.url, title=j["title"],
        location_raw=j.get("job_post_location"), description_html=text or None,
        published_at=parse_date(j.get("published_at")),
    )
    return ParseResult([job], complete=False, company_name=j.get("company_name"))


# ---- Ashby: jobs.ashbyhq.com, data in window.__appData --------------------------------------------


def ashby(body: bytes, ctx: ParseContext) -> ParseResult:
    data = _embedded_json(body, "__appData")
    board = data.get("jobBoard")
    if not isinstance(board, dict) or not isinstance(board.get("jobPostings"), list):
        # Archived pages of single jobs are empty shells: the text is loaded by JavaScript.
        raise ParseError("no job board in the page data")
    jobs = []
    for j in board["jobPostings"]:
        if j.get("isListed") is False:
            continue
        others = [x.get("locationExternalName") or x.get("locationName")
                  for x in j.get("secondaryLocations") or []]
        jobs.append(ParsedJob(
            external_id=j["id"], url=f"https://jobs.ashbyhq.com/{ctx.token}/{j['id']}",
            title=j["title"],
            location_raw=_join(j.get("locationExternalName") or j.get("locationName"), *others),
            workplace=j.get("workplaceType"),
            department=_join(j.get("departmentExternalName") or j.get("departmentName"),
                             j.get("teamExternalName") or j.get("teamName")),
            employment_type=j.get("employmentType"), published_at=parse_date(j.get("publishedDate")),
        ))
    return ParseResult(jobs, complete=_whole(ctx),
                       company_name=(data.get("organization") or {}).get("name"))


# ---- Recruitee: the page holds every offer with its full text ----------------------------------


def recruitee(body: bytes, ctx: ParseContext) -> ParseResult:
    match = re.search(r'data-component="PublicApp" data-props="([^"]*)"',
                      body.decode("utf-8", "replace"))
    if not match:
        raise ParseError("no PublicApp data on the page")
    try:
        config = json.loads(html.unescape(match[1]))["appConfig"]
        offers = config["offers"]
    except (ValueError, KeyError, TypeError) as e:
        raise ParseError(f"broken PublicApp data: {e}") from e
    jobs = []
    for j in offers:
        if j.get("status") != "published":
            continue
        texts = j.get("translations") or {}
        t: dict[str, Any] = texts.get(j.get("primaryLangCode")) or next(iter(texts.values()), {})
        pay = j.get("salary") or {}
        place = "hybrid" if j.get("hybrid") else "remote" if j.get("remote") else (
            "onsite" if j.get("onSite") else None)
        jobs.append(ParsedJob(
            # `id` is internal to the page; the public feed calls `externalId` "id".
            external_id=str(j["externalId"]),
            url=f"https://{ctx.token}.recruitee.com/o/{j['slug']}", title=t.get("title") or "",
            location_raw=_join(j.get("city"), t.get("country")), country=j.get("countryCode"),
            description_html=(t.get("descriptionHtml") or "") + (t.get("requirementsHtml") or ""),
            workplace=place, employment_type=j.get("employmentType"),
            salary_min=number(pay.get("min")), salary_max=number(pay.get("max")),
            salary_currency=pay.get("currency"), salary_period=pay.get("period"),
        ))
    return ParseResult(jobs, complete=_whole(ctx))


# ---- Personio, Teamtailor, Lever: plain HTML lists ------------------------------------------------


def personio(body: bytes, ctx: ParseContext) -> ParseResult:
    if ctx.page_type == "detail":
        return _jsonld_detail(body, ctx, r"/job/(\d+)")
    tree = HTMLParser(body)
    if tree.css_first("#tab-container") is not None:
        return _personio_until_spring_2026(tree, ctx)
    boxes = tree.css("a.job-box")
    jobs = []
    for a in boxes:
        match = re.search(r"/job/(\d+)", a.attributes.get("href") or "")
        title = _text(a.css_first(".jb-title"))
        if not match or not title:
            raise ParseError("job box without id or title")
        meta = [_text(n) for n in a.css("[class*=jobMetaItem]")]
        jobs.append(ParsedJob(
            external_id=match[1], url=f"https://{urlsplit(ctx.url).hostname}/job/{match[1]}",
            title=title,
            location_raw=meta[0] if len(meta) == 3 else None,
        ))
    counts = [_text(n) for n in tree.css("[class*=jobsGroupCount]")]
    expected = sum(int(c) for c in counts) if counts and all(c.isdigit() for c in counts) else None
    # A page without jobs gives no counts, and then it proves nothing.
    return ParseResult(jobs, complete=_whole(ctx) and expected == len(boxes) > 0,
                       expected_count=expected)


def _personio_until_spring_2026(tree: HTMLParser, ctx: ParseContext) -> ParseResult:
    """The older layout: one tab with all jobs and one tab per department or category."""
    jobs = {}
    for a in tree.css("#all a.job-box"):
        job_id = a.attributes.get("data-job-position-id")
        title = _text(a.css_first(".jb-title"))
        if not job_id or not title:
            raise ParseError("job box without id or title")
        jobs[job_id] = ParsedJob(
            external_id=job_id, url=f"https://{urlsplit(ctx.url).hostname}/job/{job_id}", title=title,
            location_raw=a.attributes.get("data-job-position-office") or None,
            department=a.attributes.get("data-job-position-department") or None,
        )
    everywhere = {a.attributes.get("data-job-position-id") for a in tree.css("a.job-box")}
    return ParseResult(list(jobs.values()), complete=_whole(ctx) and everywhere == set(jobs))


def teamtailor(body: bytes, ctx: ParseContext) -> ParseResult:
    if ctx.page_type == "detail":
        return _jsonld_detail(body, ctx, r"/jobs/(\d+)")
    tree = HTMLParser(body)
    box = tree.css_first("#jobs_list_container")
    if box is None:
        return ParseResult([], complete=False)
    jobs = []
    for li in box.css("li"):
        link = li.css_first("a[href*='/jobs/']")
        match = re.search(r"/jobs/(\d+)", link.attributes.get("href") or "") if link else None
        if not link or not match:
            continue
        titled = link.css_first("span[title]")
        title = (titled.attributes.get("title") or "") if titled else _text(link)
        # Department, place and workplace come in one line and any of them can be missing, so the
        # place is only taken when all three are there.
        line = li.css_first(".text-md") or li.css_first("span.text-base")
        parts = [p.strip() for p in _text(line).split("·")] if line else []
        jobs.append(ParsedJob(
            external_id=match[1], url=str(link.attributes["href"]), title=title,
            location_raw=parts[1] if len(parts) == 3 else None,
        ))
    # The page shows 20 jobs and then a "show more" button.
    return ParseResult(jobs, complete=_whole(ctx) and tree.css_first("#show_more_button") is None)


def lever(body: bytes, ctx: ParseContext) -> ParseResult:
    if ctx.page_type == "detail":
        return _jsonld_detail(body, ctx, r"/([0-9a-f]{8}-[0-9a-f-]{27})")
    tree = HTMLParser(body)
    if tree.css_first(".postings-wrapper, .postings-group, .posting") is None:
        raise ParseError("no list of postings")
    jobs = {}
    for p in tree.css(".posting"):
        link = p.css_first("a.posting-title")
        job_id = p.attributes.get("data-qa-posting-id")
        if not link or not job_id:
            raise ParseError("posting without id or link")
        jobs[job_id] = ParsedJob(
            external_id=job_id, url=str(link.attributes.get("href")),
            title=_text(p.css_first("[data-qa=posting-name]")),
            location_raw=_text(p.css_first(".location")) or None,
            workplace=_text(p.css_first(".workplaceTypes")).rstrip(" —").lower() or None,
            employment_type=_text(p.css_first(".commitment")) or None,
        )
    return ParseResult(list(jobs.values()), complete=_whole(ctx))


# ---- One job with schema.org data ------------------------------------------------------------------


def _jsonld_detail(body: bytes, ctx: ParseContext, id_pattern: str) -> ParseResult:
    match = re.search(id_pattern, ctx.url)
    if not match:
        raise ParseError("no job id in the address")
    for node in HTMLParser(body).css('script[type="application/ld+json"]'):
        try:
            data = json.loads(node.text(), strict=False)  # raw line breaks inside texts are common
        except ValueError:
            continue
        if not isinstance(data, dict) or data.get("@type") != "JobPosting":
            continue
        places = data.get("jobLocation") or []
        places = places if isinstance(places, list) else [places]
        address = [(p.get("address") or {}) for p in places if isinstance(p, dict)]
        cities = [_join(a.get("addressLocality"), a.get("addressCountry")) for a in address
                  if isinstance(a, dict)]
        job = ParsedJob(
            external_id=match[1], url=ctx.url, title=data.get("title") or "",
            location_raw="; ".join(c for c in cities if c) or None,
            description_html=html.unescape(data.get("description") or "") or None,
            published_at=parse_date(data.get("datePosted")),
        )
        org = data.get("hiringOrganization")
        return ParseResult([job], complete=False,
                           company_name=org.get("name") if isinstance(org, dict) else None)
    raise ParseError("no JobPosting data on the page")


PARSERS: dict[str, Parser] = {
    "archive_greenhouse": greenhouse,
    "archive_ashby": ashby,
    "archive_recruitee": recruitee,
    "archive_personio": personio,
    "archive_teamtailor": teamtailor,
    "archive_lever": lever,
    "archive_lever_eu": lever,
}
