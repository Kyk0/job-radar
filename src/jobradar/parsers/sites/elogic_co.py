"""Parser for the Elogic Commerce career site."""
import json
import re
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser

from jobradar.parsers.base import ParseContext, ParsedJob, ParseError, ParseResult, parse_date

VERSION = "1"

EMAIL = re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)+")
PHONE = re.compile(r"\+\d[\d\s().-]{7,}\d")


def text(node) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""


def job_id(url: str) -> str:
    m = re.fullmatch(r"/careers/([^/]+)/?", urlsplit(url).path)
    if not m or m.group(1) == "page":
        raise ParseError(f"no job id in {url}")
    return m.group(1)


def job_posting(tree) -> dict:
    """The JobPosting object from JSON-LD, or an empty dict."""
    for script in tree.css('script[type="application/ld+json"]'):
        try:
            data = json.loads(script.text(), strict=False)
        except ValueError:
            continue
        if not isinstance(data, dict):
            continue
        for item in data.get("@graph", [data]):
            if isinstance(item, dict) and item.get("@type") == "JobPosting":
                return item
    return {}


def parse_detail(tree, ctx: ParseContext) -> ParseResult:
    content = tree.css_first("main.vacancy-page .nsc-content-inner")
    title = text(tree.css_first("main.vacancy-page h1"))
    if content is None or not title:
        raise ParseError("no job text or title")
    posting = job_posting(tree)
    kind = posting.get("employmentType")
    if isinstance(kind, list):
        kind = ", ".join(str(k) for k in kind)
    job = ParsedJob(
        external_id=job_id(ctx.url), url=ctx.url, title=title,
        description_html=PHONE.sub("", EMAIL.sub("", content.html)),
        location_raw=text(tree.css_first(".nsc-hero-address")) or None,
        published_at=parse_date(posting.get("datePosted")),
        employment_type=kind or None,
    )
    return ParseResult([job], complete=False)


def parse(body: bytes, ctx: ParseContext) -> ParseResult:
    tree = LexborHTMLParser(body)
    if ctx.page_type == "detail":
        return parse_detail(tree, ctx)
    box = tree.css_first("ul.filter-careers-items")
    if box is None:
        raise ParseError("no vacancy list")
    jobs = []
    for card in box.css("li.new-car_item"):
        a = card.css_first("a.new-car_link[href]")
        title = text(card.css_first(".new-car_title"))
        if a is None or not title:
            raise ParseError("job card without link or title")
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        jobs.append(ParsedJob(job_id(url), url, title,
                              location_raw=text(card.css_first(".new-car_place")) or None))
    pages = []
    for a in tree.css(".careers-pagination a[href]"):
        url = urljoin(ctx.url, a.attributes.get("href") or "")
        if url != ctx.url and url not in pages:
            pages.append(url)
    # the header counter is the total over all pages
    count = re.match(r"\d+", text(tree.css_first(".total-filter-items")))
    next_urls = [(j.url, "detail") for j in jobs] + [(u, "page") for u in pages]
    return ParseResult(jobs, complete=not pages, next_urls=next_urls,
                       expected_count=int(count.group()) if count else None)
