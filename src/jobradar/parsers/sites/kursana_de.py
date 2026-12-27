"""Parser for the Kursana (DE) career site."""
import json
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser, LexborNode

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult, parse_date

VERSION = "1"
JOB_PATH = re.compile(r"/detail/job/(\d+)/?$")
EMAIL = re.compile(r"[\w.+-]+(?:@|\s?\(at\)\s?)[\w-]+(?:\.[\w-]+)+")
PHONE = re.compile(r"(?:\+49|\b0)\d{1,5}(?:[ \t/().–-]{0,3}\d){5,}")


def job_id(url: str) -> str:
    m = JOB_PATH.search(urlsplit(url).path)
    if not m:
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def posting(tree: LexborHTMLParser) -> dict:
    for script in tree.css('script[type="application/ld+json"]'):
        try:
            data = json.loads(script.text())
        except ValueError:
            continue
        if not isinstance(data, dict):
            continue
        for item in data.get("@graph", [data]):
            if isinstance(item, dict) and item.get("@type") == "JobPosting":
                return item
    return {}


def parse_detail(tree: LexborHTMLParser, ctx: ParseContext) -> ParseResult:
    box = tree.css_first("div.jobDetail")
    if box is None:
        raise ParseError("no job detail")
    data = posting(tree)
    location = text(box.css_first(".header-subline .location-content p")) or None
    title = " ".join(str(data.get("title") or "").split())
    if not title:
        title = text(box.css_first("h1"))
        if location:  # the heading appends " in <place>"
            title = title.removesuffix(f" in {location}")
    if not title:
        raise ParseError("no job title")
    description = None
    content = box.css_first("div.jobDescription")
    if text(content):
        description = PHONE.sub("", EMAIL.sub("", content.html))
    return ParseResult([ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=title,
        description_html=description, location_raw=location,
        employment_type=text(box.css_first(".formofemployment-content p")) or None,
        published_at=parse_date(data.get("datePosted")),
    )], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    # Only this location's list; "neighbor jobs" of other locations use a different frame.
    box = tree.css_first("div.frame-type-nijobs_listforlocation")
    if box is None:
        raise ParseError("no job list")
    host = urlsplit(ctx.url).netloc
    jobs: dict[str, ParsedJob] = {}
    for item in box.css("ul.jobList > li"):
        link = item.css_first("a[href]")
        if link is None:
            continue
        url = urljoin(ctx.url, link.attributes.get("href") or "")
        if urlsplit(url).netloc != host:
            continue
        title = text(item.css_first(".jobTitle"))
        if not title:
            raise ParseError(f"no title for {url}")
        key = job_id(url)
        jobs[key] = ParsedJob(external_id=key, url=url, title=title)
    found = list(jobs.values())
    return ParseResult(found, next_urls=[(j.url, "detail") for j in found])
