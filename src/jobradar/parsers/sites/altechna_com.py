import json
import re
from urllib.parse import urljoin, urlsplit

from dateutil import parser as dateparser
from selectolax.lexbor import LexborHTMLParser

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult

VERSION = "1"

# Spontaneous applications are listed among the positions but are not open jobs.
GENERAL = re.compile(r"open-application|spontaneous")
PAY = re.compile(
    r"(?:pay|salary|wage)\s*:?\s*\$\s?([\d,]+(?:\.\d+)?)(?:\s*[-–—]\s*\$?\s?([\d,]+(?:\.\d+)?))?"
    r"\s*(?:/|per |an )\s*(annual|year|annum|month|hour|hr)",
    re.I,
)


def clean(node) -> str:
    return " ".join(node.text().split()) if node else ""


def slug(url: str) -> str:
    return urlsplit(url).path.rstrip("/").rsplit("/", 1)[-1]


def parse_list(tree, ctx: ParseContext) -> ParseResult:
    box = tree.css_first(".positions-list")
    if box is None:
        raise ParseError("positions list not found")
    jobs = {}
    for item in box.css("li"):
        link = item.css_first("a[href]")
        heading = item.css_first(".positions-archive-title")
        if link is None or heading is None:
            continue
        url = urljoin(ctx.url, link.attributes.get("href") or "")
        key = slug(url)
        if "/career/" not in url or GENERAL.search(key):
            continue
        details = [clean(li) for li in item.css(".positions-archive-details li")]
        jobs[key] = ParsedJob(
            external_id=key,
            url=url,
            title=clean(heading),
            location_raw=details[0] if details else None,
            department=details[1] if len(details) > 1 else None,
        )
    found = list(jobs.values())
    return ParseResult(jobs=found, next_urls=[(j.url, "detail") for j in found])


def published(tree):
    for script in tree.css('script[type="application/ld+json"]'):
        match = re.search(r'"datePublished"\s*:\s*("[^"]*")', script.text())
        if match:
            return dateparser.isoparse(json.loads(match.group(1)))
    return None


def parse_detail(tree, ctx: ParseContext) -> ParseResult:
    title = clean(tree.css_first("main h1"))
    content = tree.css_first(".single-career-content-wrap")
    if not title or content is None:
        raise ParseError("job page structure not found")
    fields = {}
    for li in tree.css(".single-career-details li"):
        value = clean(li.css_first("span"))
        if value:
            fields[clean(li).removesuffix(value).strip().lower()] = value
    entry = content.css_first(".entry")
    job = ParsedJob(
        external_id=slug(ctx.url),
        url=ctx.url,
        title=title,
        location_raw=fields.get("location"),
        department=fields.get("department"),
        employment_type=fields.get("employment type"),
        description_html=entry.html if entry else None,
        published_at=published(tree),
    )
    pay = PAY.search(clean(entry))
    if pay:
        low, high, period = pay.groups()
        job.salary_min = float(low.replace(",", ""))
        job.salary_max = float((high or low).replace(",", ""))
        job.salary_currency = "USD"
        period = period.lower()
        job.salary_period = {"month": "month", "hour": "hour", "hr": "hour"}.get(period, "year")
    return ParseResult(jobs=[job])


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body.decode("utf-8", errors="replace"))
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    return parse_list(tree, ctx)
