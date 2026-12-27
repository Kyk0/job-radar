"""Parser for the BAA Training career site."""
import json
import re
from urllib.parse import urlencode

from selectolax.lexbor import LexborHTMLParser

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"
BASE = "https://baatraining.com/careers"
PAGE_SIZE = 8  # the site's own "load more" step


def clean(value) -> str | None:
    return " ".join(str(value or "").split()) or None


def job_id(slug: str) -> str:
    m = re.search(r"-(\d+)$", slug)
    return m.group(1) if m else slug


def scrub(markup: str) -> str:
    """Drop contact emails and international phone numbers."""
    markup = re.sub(r"(?:mailto:)?[\w.+-]+@[\w-]+(?:\.[\w-]+)+", "", markup)
    return re.sub(r"(?:tel:)?\+\d[\d ()-]{7,}\d", "", markup)


def salary(text: str | None, low=None, high=None) -> dict:
    if low is None and high is None:
        return {}
    euro = re.search(r"€|\bEUR\b", text or "")
    return {"salary_min": float(low) if low is not None else None,
            "salary_max": float(high) if high is not None else None,
            "salary_currency": "EUR" if euro else None}


def list_data(body: bytes, page_type: str) -> tuple[list, bool, int | None]:
    """Jobs, has-more flag and total: from the page script, or from the AJAX JSON of further pages."""
    source = body.decode("utf-8", "replace")
    try:
        if source.lstrip().startswith("{"):
            data = json.loads(source)
            return data["jobs"], bool(data["hasMore"]), data.get("total")
        start = re.search(r"function careerList\(\)\s*\{\s*return\s*\{\s*jobs:\s*", source)
        if not start:
            raise ParseError(f"no job list on {page_type}")
        jobs, end = json.JSONDecoder().raw_decode(source, start.end())
    except (json.JSONDecodeError, KeyError) as exc:
        raise ParseError(f"bad job data: {exc}") from exc
    tail = source[end:end + 300]
    more = re.search(r"hasMore:\s*(true|false)", tail)
    total = re.search(r"total:\s*(\d+)", tail)
    if not more:
        raise ParseError("no hasMore flag")
    return jobs, more.group(1) == "true", int(total.group(1)) if total else None


def parse_list(body: bytes, ctx: ParseContext) -> ParseResult:
    items, has_more, total = list_data(body, ctx.page_type)
    jobs = []
    for item in items:
        slug, title = item.get("slug"), clean(item.get("title"))
        if not slug or not title:
            raise ParseError("job without slug or title")
        location = ", ".join(filter(None, (clean(item.get("city")), clean(item.get("country")))))
        content = item.get("content")
        jobs.append(ParsedJob(
            external_id=job_id(slug), url=f"{BASE}/{slug}", title=title,
            location_raw=location or None, country=clean(item.get("country")),
            department=clean(item.get("department")),
            description_html=scrub(content) if content else None,
            **salary(item.get("salary"), item.get("salary_from"), item.get("salary_to")),
        ))
    next_urls = [(j.url, "detail") for j in jobs]
    if has_more and jobs:
        m = re.search(r"[?&]offset=(\d+)", ctx.url)
        offset = (int(m.group(1)) if m else 0) + len(items)
        next_urls.append((f"{BASE}/ajax/jobs?{urlencode({'offset': offset, 'limit': PAGE_SIZE})}", "page"))
    return ParseResult(jobs, complete=not has_more and ctx.page_type == "listing",
                       next_urls=next_urls, expected_count=total)


def parse_detail(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    heading = tree.css_first("main article h1")
    content = tree.css_first("main article div.career-content")
    m = re.search(r"/careers/([^/?#]+)", ctx.url)
    if heading is None or content is None or not m:
        raise ParseError("not a job page")
    facts = {}
    for dt in tree.css("main article dl dt"):
        dd = dt.parent.css_first("dd")
        if dd is not None:
            facts[clean(dt.text()).upper()] = clean(dd.text())
    pay = {}
    for p in tree.css("main article p"):
        line = clean(p.text()) or ""
        found = re.match(r"Salary\b.*?(\d+(?:\.\d+)?)\D+?(\d+(?:\.\d+)?)", line)
        if found:
            pay = salary(line, found.group(1), found.group(2))
            break
    location = ", ".join(filter(None, (facts.get("CITY"), facts.get("COUNTRY"))))
    return ParseResult([ParsedJob(
        external_id=job_id(m.group(1)), url=ctx.url, title=clean(heading.text()),
        description_html=scrub(content.html), location_raw=location or None,
        country=facts.get("COUNTRY"), department=facts.get("DEPARTMENT"), **pay,
    )], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    return parse_detail(body, ctx) if ctx.page_type == "detail" else parse_list(body, ctx)
