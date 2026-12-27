"""Parser for the Billa (AT) job list on rewe-group.jobs."""
import json
import re
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

from selectolax.lexbor import LexborHTMLParser

from jobradar.parsers.base import (ParseContext, ParsedJob, ParseError, ParseResult,
                                   number, parse_date)

VERSION = "1"
JOB_PATH = re.compile(r"^/(?:de|en)/jobs/(\d[\w-]*)/?$")


def text(node) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def job_id(url: str) -> str:
    m = JOB_PATH.match(urlsplit(url).path)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def with_limit(url: str, limit: int) -> str:
    parts = urlsplit(url)
    query = dict(parse_qsl(parts.query, keep_blank_values=True))
    query["limit"] = str(limit)
    return urlunsplit(parts._replace(query=urlencode(query)))


def parse_list(tree, ctx: ParseContext) -> ParseResult:
    box = tree.css_first("#search-results")
    if box is None:
        raise ParseError("no job list")
    m = re.match(r"([\d.]+)\s*Jobs?\b", text(tree.css_first("#jobsCount")))
    total = int(m.group(1).replace(".", "")) if m else None
    jobs = {}
    for a in box.css("a[href]"):
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        parts = urlsplit(url)
        if parts.netloc != urlsplit(ctx.url).netloc or not JOB_PATH.match(parts.path):
            continue
        title_node = a.css_first("p.text-xl")
        if title_node is None:
            raise ParseError("job card without title")
        for hidden in title_node.css(".sr-only"):
            hidden.decompose()
        # direct child spans only: the "more locations" hint sits in a nested div
        place = a.css("[title='Ort'] > span:not(.iconify)")
        jobs[url] = ParsedJob(
            job_id(url), url, text(title_node),
            location_raw=" ".join(text(s) for s in place) or None)
    if not jobs and total != 0:
        raise ParseError("job list is empty without a zero count")
    complete = total is not None and len(jobs) >= total
    next_urls = [(url, "detail") for url in jobs]
    # "Mehr laden" has no link; ask for the whole list through the limit parameter
    if total is not None and not complete and ctx.page_type == "listing":
        next_urls.append((with_limit(ctx.url, total), "page"))
    return ParseResult(list(jobs.values()), complete=complete,
                       next_urls=next_urls, expected_count=total)


def posting(tree) -> dict:
    for script in tree.css("script[type='application/ld+json']"):
        try:
            data = json.loads(script.text(), strict=False)
        except ValueError:
            continue
        if isinstance(data, dict) and data.get("@type") == "JobPosting":
            return data
    raise ParseError("no JobPosting data")


def locations(data: dict) -> str | None:
    places = data.get("jobLocation") or []
    out = []
    for place in places if isinstance(places, list) else [places]:
        adr = place.get("address") or {}
        city = " ".join(filter(None, (adr.get("postalCode"), adr.get("addressLocality"))))
        out.append(", ".join(filter(None, (adr.get("streetAddress"), city))))
    return "; ".join(filter(None, out)) or None


def description(tree) -> str | None:
    parts = []
    # the sidebar (contact person), equality statement and video are left out
    for section in tree.css("section.functions, section#functions, section#skills, "
                            "section#workingtime-note, section#offers"):
        for node in section.css("h1, .iconify, img, svg, button, form"):
            node.decompose()
        if text(section):
            parts.append(section.html)
    out = "\n".join(parts)
    out = re.sub(r"[\w.+-]+@[\w-]+(\.[\w-]+)+", "", out)
    out = re.sub(r"(\+43|\b0)[\s/()-]*\d(?:[\s/()-]*\d){6,}", "", out)
    return out or None


def parse_detail(tree, ctx: ParseContext) -> ParseResult:
    data = posting(tree)
    job = ParsedJob(
        job_id(ctx.url), ctx.url, " ".join(str(data.get("title") or "").split()),
        location_raw=locations(data),
        description_html=description(tree),
        employment_type=data.get("employmentType") or None,
        published_at=parse_date(data.get("datePosted")))
    if not job.title:
        raise ParseError("no title")
    salary = data.get("baseSalary") or {}
    low = number(salary.get("minValue"))
    if low:
        job.salary_min = low
        job.salary_currency = salary.get("currency")
        # maxValue is a filler (10000), so only the minimum is kept
        if "monatlich" in text(tree.css_first("main")):
            job.salary_period = "month"
    return ParseResult([job], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    return parse_detail(tree, ctx) if ctx.page_type == "detail" else parse_list(tree, ctx)
